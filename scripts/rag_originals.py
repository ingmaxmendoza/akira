"""Index the ORIGINAL documents behind the source notes, whole, so questions can reach detail the notes left out.

Fills two tables of rag_store/akira.sqlite: `originals` (full text, with [p. N], [slide N] or [m:ss] marks)
and `passages` (pieces of it with their embedding). Never writes to the vault or to Zotero.

Texts that could not be read from Zotero (scans, videos, web pages) are in rag_store/originals/, listed in its
index.csv. Unlike the rest of rag_store, that folder can NOT be regenerated: keep it.

Usage:
    python scripts/rag_originals.py             # dry run: what would be read
    python scripts/rag_originals.py --live      # incremental
    python scripts/rag_originals.py --self-test
"""
import argparse
import csv
import html
import json
import re
import sys
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

import rag_utils as U

sys.stdout.reconfigure(errors="replace")
SIZE, OVERLAP = 1200, 150
MARK = re.compile(r"^(?:\[(p\. \d+|slide \d+|\d+:\d\d(?::\d\d)?)\]|## (\d{3}) .*)[ \t]*", re.M)


def find_files(cfg) -> dict[str, Path]:
    """stem -> original file, for every source note that has one."""
    root = Path(cfg["vault"]["repo_path"])
    storage = Path(cfg["zotero"]["storage_path"])
    data = json.loads(Path(cfg["zotero"]["export_path"]).read_text(encoding="utf-8-sig"))
    items = data["items"] if isinstance(data, dict) else data
    attached = {i["itemKey"]: [Path(a["path"]) for a in i.get("attachments", []) if a.get("path")]
                for i in items if i.get("itemKey")}
    known, index = {}, root / "rag_store" / "originals" / "index.csv"
    if index.exists():
        with open(index, encoding="utf-8-sig", newline="") as f:
            known = {r["note"]: index.parent / r["file"] for r in csv.DictReader(f) if r["file"]}

    out = {}
    for note in sorted((U.resolve_vault_path(cfg) / "sources").glob("*.md")):
        if note.stem in known:
            out[note.stem] = known[note.stem]
            continue
        meta, _ = U.parse_frontmatter(note.read_text(encoding="utf-8", errors="replace"))
        found = [Path(p.strip()) for k in ("pdf", "attachment") for p in str(meta.get(k) or "").split(" | ") if p.strip()]
        for k in ("zotero-key", "item-key"):
            key = str(meta.get(k) or "")
            if re.fullmatch(r"[A-Z0-9]{8}", key):
                found += [*sorted((storage / key).glob("*")), *attached.get(key, [])]
        found = [p for p in found if p.is_file() and p.suffix.lower() in READERS
                 and not re.search(r"_part\d+-of-\d+", p.name)]
        if found:
            out[note.stem] = found[0]
    return out


def read_pdf(path):
    import fitz
    fitz.TOOLS.mupdf_display_errors(False)
    with fitz.open(path) as doc:
        return "\n".join(f"[p. {i}]\n{page.get_text()}" for i, page in enumerate(doc, 1))


def read_pptx(path):
    from pptx import Presentation
    out = []
    for i, slide in enumerate(Presentation(path).slides, 1):
        parts = [s.text_frame.text for s in slide.shapes if s.has_text_frame]
        parts += [" | ".join(c.text for c in row.cells) for s in slide.shapes if s.has_table for row in s.table.rows]
        if slide.has_notes_slide:
            parts.append(slide.notes_slide.notes_text_frame.text)
        out.append(f"[slide {i}]\n" + "\n".join(p for p in parts if p.strip()))
    return "\n".join(out)


def read_html(path):
    t = path.read_text(encoding="utf-8", errors="replace")
    t = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer)\b.*?</\1>", " ", t)
    t = re.sub(r"(?i)<(br|/p|/div|/li|/h\d|/tr)[^>]*>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t\xa0]+", " ", t)).strip()


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


READERS = {".pdf": read_pdf, ".pptx": read_pptx, ".html": read_html, ".htm": read_html, ".txt": read_text, ".md": read_text}


# letters that some PDFs store as one odd character: "speciﬁc", "Disrupঞva", "diΩerent"
JOINED = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "ঞ": "ti", "ࢼ": "ti", "ঠ": "tí"}
READER = 2                                        # raise it when the cleaning changes, so every file is read again


def clean_text(text: str) -> str:
    """Whole words, so that exact search finds them."""
    # some PDFs carry broken characters that SQLite cannot store
    text = text.encode("utf-8", "ignore").decode("utf-8").replace("\x00", "")
    text = re.sub(r"(?<=[a-z])\u2126|\u2126(?=[a-z]{2})", "ff", text)
    text = re.sub("[" + "".join(JOINED) + "]", lambda m: JOINED[m[0]], text)
    text = re.sub(r"[\U0001d400-\U0001d7ff]", lambda m: unicodedata.normalize("NFKC", m[0]), text)
    text = re.sub(r"\xad\s*", "", text)
    cut = re.compile(r"([^\W\d_]+)- ?\n ?([^\W\d_]+)")
    words = set(re.findall(r"[^\W\d_]+", cut.sub(" ", text).lower()))

    def join(m):                                  # "posthuma-/nismo" is one word, "self-/organizing" keeps its hyphen
        one = m[1] + m[2]
        whole = m[2][0].islower() and (one.lower() in words or not {m[1].lower(), m[2].lower()} <= words)
        return one if whole else f"{m[1]}-{m[2]}"
    return cut.sub(join, text)


def read_original(path: Path) -> str:
    return clean_text(READERS[path.suffix.lower()](path))


def split_passages(text: str) -> list[tuple[str, str]]:
    """Pieces of about SIZE characters as (where, text). `where` is the page, slide or minute the piece starts on."""
    marks, clean, last, video = [], "", 0, ""
    for m in MARK.finditer(text):
        clean += text[last:m.start()]
        last = m.end()
        if m.group(2):
            video = f"video {m.group(2)}, "
        marks.append((len(clean), video + (m.group(1) or "0:00")))
    clean += text[last:]
    out, start = [], 0
    while start < len(clean):
        end = min(start + SIZE, len(clean))
        if end < len(clean):
            cut = max(clean.rfind("\n", start, end), clean.rfind(". ", start, end) + 1)
            if cut > start + SIZE // 2:
                end = cut
        piece = re.sub(r"\s+", " ", clean[start:end]).strip()
        if len(piece) > 40:
            first = start + len(clean[start:end]) - len(clean[start:end].lstrip())
            out.append((next((w for at, w in reversed(marks) if at <= first), ""), piece))
        if end >= len(clean):
            break
        start = max(end - OVERLAP, start + 1)
    return out


def _load(job):
    stem, path = job
    try:
        return stem, path, read_original(path)
    except Exception as e:                       # one unreadable file must not stop the rest
        return stem, path, e


def index_originals(cfg, live: bool):
    con = U.open_db(cfg)
    files = find_files(cfg)
    sig = {s: f"{p}|{p.stat().st_size}|{int(p.stat().st_mtime)}|{READER}" for s, p in files.items()}
    done = dict(con.execute("SELECT stem, sig FROM originals"))
    todo = [(s, p) for s, p in files.items() if done.get(s) != sig[s]]
    gone = set(done) - set(files)
    print(f"originals={len(files)} to_read={len(todo)} deleted={len(gone)} live={live}")
    if not live:
        for s, p in todo:
            print(f"would read: {s} <- {p.name}")
        return
    for s in gone:
        con.execute("DELETE FROM originals WHERE stem=?", (s,))
        con.execute("DELETE FROM passages WHERE stem=?", (s,))
    titles = dict(con.execute("SELECT stem, title FROM pages"))
    prefix, total = cfg["lmstudio"].get("passage_prefix", ""), 0
    with ProcessPoolExecutor(6) as pool:
        for stem, path, text in pool.map(_load, todo):
            if isinstance(text, Exception):
                print(f"UNREADABLE: {stem} <- {path.name}: {text}")
                continue
            parts = split_passages(text)
            if not parts:
                print(f"NO TEXT: {stem} <- {path.name}")
            title = titles.get(stem, stem)
            vecs = U.embed_texts([f"{title}\n{t}" for _, t in parts], cfg, prefix) if parts else []
            con.execute("DELETE FROM passages WHERE stem=?", (stem,))
            con.executemany("INSERT INTO passages(stem, loc, text, embedding) VALUES(?,?,?,?)",
                            [(stem, w, t, v.astype(np.float16).tobytes()) for (w, t), v in zip(parts, vecs)])
            con.execute("INSERT OR REPLACE INTO originals VALUES(?,?,?,?)", (stem, str(path), sig[stem], text))
            con.commit()                         # so an interrupted run continues where it was
            total += len(parts)
    if todo or gone:
        con.executescript("DELETE FROM passages_fts; INSERT INTO passages_fts(rowid, text) SELECT id, text FROM passages;")
        con.commit()
    print(f"read={len(todo)} new_passages={total}")


def self_test():
    text = "[p. 1]\n" + "Uno dos tres. " * 100 + "\n[p. 2]\n" + "Cuatro cinco seis. " * 100
    got = split_passages(text)
    assert got[0][0] == "p. 1" and got[-1][0] == "p. 2" and not any("[p." in t for _, t in got)
    assert "".join(t for _, t in got).count("seis") >= 100, "text was lost"
    course = "## 001 One\n\n[0:00] " + "aaa bbb. " * 20 + "\n\n## 002 Two\n\n[1:05] " + "ccc ddd. " * 200
    assert split_passages(course)[0][0] == "video 001, 0:00" and split_passages(course)[-1][0] == "video 002, 1:05"
    assert split_passages("short") == []
    assert clean_text("speciﬁc Disrupঞva di\u2126erent 5 \u2126") == "specific Disruptiva different 5 \u2126"
    assert clean_text("el posthuma-\nnismo, a self and organizing, self-\norganizing, propor\xad\nción") == \
        "el posthumanismo, a self and organizing, self-organizing, proporción"
    print("self-test ok")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Index the original documents behind the source notes")
    ap.add_argument("--live", action="store_true", help="actually write (default: dry run)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    self_test() if a.self_test else index_originals(U.load_config(), live=a.live)
