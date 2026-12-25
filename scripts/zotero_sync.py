"""Zotero -> vault source-stub sync. The ONLY source ingest path (AKIRA-V3.md §5).

Reads a Better BibTeX JSON export (has citation keys, item keys, and PDF
attachment paths — plain CSL JSON has none of those), skips items already in
settings/core/zotero-bridge.md or whose Zotero key is on a page (also an archived
one), and for each new item:
  - writes a stub to <vault>/sources/{author-year-slug}.md
  - appends a row to the bridge ledger
  - appends a line to settings/log/ingest.md

Dry-run by default; --live to write.
Usage:
    python scripts/zotero_sync.py                       # export path from rag.toml [zotero]
    python scripts/zotero_sync.py --collection "design" --live   # one Zotero collection
    python scripts/zotero_sync.py --export path.json --live
    python scripts/zotero_sync.py --self-test
"""
import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

import rag_utils as U

BRIDGE_REL = Path("settings/core/zotero-bridge.md")
INGEST_LOG_REL = Path("settings/log/ingest.md")


def load_export(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, list):
        sys.exit("This looks like a plain CSL JSON export — it has no Zotero keys or "
                 "PDF paths. Re-export from Zotero as 'Better BibTeX JSON'.")
    return data["items"]


def ledger_citekeys(bridge_path: Path) -> set[str]:
    if not bridge_path.is_file():
        return set()
    keys = set()
    for line in bridge_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*([^|]+?)\s*\|", line)
        if m and m.group(1) not in ("citekey", "---"):
            keys.add(m.group(1))
    return keys


def page_keys(root: Path, vault: Path) -> set[str]:
    """Zotero keys in the frontmatter of source pages, archived ones included: some have no citekey yet."""
    keys = set()
    for page in [*(vault / "sources").glob("*.md"), *(root / "settings/archive/source").glob("*.md")]:
        head = page.read_text(encoding="utf-8").split("\n---", 1)[0]
        for line in re.findall(r"^(?:zotero-key|attachment|pdf):(.*)$", head, re.M):
            keys.update(re.findall(r"\b[A-Z0-9]{8}\b", line))
    return keys


def is_known(item: dict, citekeys: set[str], keys: set[str]) -> bool:
    own = {item.get("itemKey")} | {Path(a.get("path", "")).parent.name for a in item.get("attachments", [])}
    return item.get("citationKey") in citekeys or bool(own & keys)


def main_creators(item: dict) -> list[dict]:
    """The authors; without them the editors, or whoever comes first (presenter, programmer, director)."""
    people = item.get("creators", [])
    for kind in (None, "author", "editor", people[0].get("creatorType") if people else ""):
        found = [c for c in people if c.get("creatorType") == kind]
        if found:
            return found
    return []


def site(item: dict) -> str:
    return item.get("publicationTitle") or item.get("publisher") or ""


def first_author(item: dict) -> str:
    for c in main_creators(item):
        return c.get("lastName") or c.get("name") or ""
    return site(item).split(",")[0]  # "Wikipedia, la enciclopedia libre" -> wikipedia-2026-...


def item_year(item: dict) -> str:
    m = re.search(r"\d{4}", str(item.get("date", "")))
    return m.group(0) if m else "n.d."


def make_stem(item: dict) -> str:
    author = U.slugify(first_author(item)) or "anon"
    title_slug = "-".join(U.slugify(item.get("title", "untitled")).split("-")[:4])
    year = item_year(item).replace(".", "")  # vault convention: -nd- not -n.d.-
    return f"{author}-{year}-{title_slug}".strip("-")


def find_pdf(item: dict) -> tuple[str, str]:
    """Return (pdf_path, storage_key). pdf_path is only set for a .pdf
    attachment. storage_key is the ATTACHMENT's own storage-folder name
    (bug fix: this used to fall back to the item key for non-PDF attachments
    like .html snapshots — item key != storage key, so that key pointed at
    a storage/ folder that doesn't exist). Falls back to the item key only
    when there's no attachment with a real storage folder at all."""
    atts = item.get("attachments", [])
    pdf_path = next((a.get("path", "") for a in atts if a.get("path", "").lower().endswith(".pdf")), "")
    for p in ([pdf_path] if pdf_path else []) + [a.get("path", "") for a in atts]:
        if not p:
            continue
        parent = Path(p).parent.name
        if re.fullmatch(r"[A-Z0-9]{8}", parent):
            return pdf_path, parent
    return pdf_path, item.get("itemKey", "")


def apa7(item: dict) -> str:
    # ponytail: minimal APA7 — authors (Family, I.), (year), title, container/publisher.
    # Upgrade path: citeproc-py if edge cases (editors, editions, DOIs) start to matter.
    names = []
    for c in main_creators(item):
        if c.get("name"):
            names.append(c["name"])
        elif c.get("lastName"):
            initials = " ".join(f"{p[0]}." for p in (c.get("firstName") or "").split() if p)
            names.append(f"{c['lastName']}, {initials}".rstrip(", "))
    authors = ", ".join(names[:-1]) + (", & " if len(names) > 1 else "") + names[-1] if names else site(item) + "." * bool(site(item)) or "Anon"
    tail = site(item) if names else ""
    apa = f"{authors} ({item_year(item)}). {item.get('title', 'Untitled')}."
    return f"{apa} {tail}." if tail else apa


def build_stub(item: dict, stem: str) -> str:
    """Same fields as templates/source.md, plus status: stub."""
    pdf, zkey = find_pdf(item)
    file = pdf or next((a["path"] for a in item.get("attachments", []) if zkey in a.get("path", "")), "")
    citekey = item.get("citationKey", "")
    text = lambda s: json.dumps(s, ensure_ascii=False)
    fm = [
        f"title: {text(item.get('title', 'Untitled'))}",
        "type: source",
        "source-type:",
        "tags: []",
        "topics: []",
        "related: []",
        "challenges: []",
        "challenged-by: []",
        "lang:",
        "status: stub",
        f"zotero-key: {zkey}",
        f"citekey: {citekey}",
        f"attachment: '{file}'" if file else "attachment:",
        f"apa7: {text(apa7(item))}",
        f"zotero-uri: zotero://select/items/@{citekey}",
        f"url: {item.get('url', '')}".rstrip(),
        "accessed:",
    ]
    return ("---\n" + "\n".join(fm) + "\n---\n\n"
            f"# {item.get('title', 'Untitled')}\n\n"
            "## Summary\n\n- TODO\n\n## Quotations\n\n- TODO\n\n## See also\n\n- TODO\n")   # TODO: what the workers look for


def sync(export_path: Path, live: bool, collection: str = "") -> int:
    root = U.repo_root()
    cfg = U.load_config(root)
    vault = U.resolve_vault_path(cfg)
    sources = vault / "sources"
    bridge = root / BRIDGE_REL
    log = root / INGEST_LOG_REL
    known, keys = ledger_citekeys(bridge), page_keys(root, vault)
    today = date.today().isoformat()
    taken = {p.stem for p in sources.glob("*.md")}
    if live:
        log.parent.mkdir(parents=True, exist_ok=True)
    new = 0
    for item in load_export(export_path):
        citekey = item.get("citationKey")
        if not citekey or is_known(item, known, keys):
            continue
        if collection and collection not in item.get("collections", []):
            continue
        stem = make_stem(item)
        if stem in taken:
            print(f"SKIP {citekey}: sources/{stem}.md already exists (the item is twice in Zotero, or add it to the ledger)")
            continue
        taken.add(stem)
        new += 1
        print(f"{'WRITE' if live else 'WOULD WRITE'} sources/{stem}.md  ({citekey}) {item.get('collections') or ''}")
        if live:
            (sources / f"{stem}.md").write_text(build_stub(item, stem), encoding="utf-8", newline="\n")
            with open(bridge, "a", encoding="utf-8") as f:
                f.write(f"| {citekey} | {stem} | {today} |\n")
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"{today} | ingest | {stem} | zotero:{citekey}\n")
    print(f"{new} new item(s)" + ("" if live else " — dry run, use --live to write"))
    return new


def self_test():
    item = {
        "citationKey": "baudrillard1981simulacra", "itemKey": "ZZ99ZZ99",
        "title": "Simulacra and Simulation", "date": "1981", "publisher": "Galilée",
        "creators": [{"creatorType": "author", "lastName": "Baudrillard", "firstName": "Jean"}],
        "attachments": [{"path": r"C:\Zotero\storage\AB12CD34\baudrillard.pdf"}],
    }
    assert make_stem(item) == "baudrillard-1981-simulacra-and-simulation"
    assert find_pdf(item) == (r"C:\Zotero\storage\AB12CD34\baudrillard.pdf", "AB12CD34")
    assert apa7(item) == "Baudrillard, J. (1981). Simulacra and Simulation. Galilée."
    stub = build_stub(item, make_stem(item))
    assert "zotero-key: AB12CD34" in stub and "status: stub" in stub
    assert "Galilée" in stub and "attachment: 'C:" in stub and "TODO" in stub
    assert ledger_citekeys(Path("nonexistent")) == set()
    slides = {"itemKey": "P1P1P1P1", "title": "El análisis del árbol de funciones", "date": "2026", "attachments": [],
              "creators": [{"creatorType": "presenter", "lastName": "Peña", "firstName": "Ana"}]}
    assert make_stem(slides) == "pena-2026-el-analisis-del-arbol"
    assert apa7(slides).startswith("Peña, A. (2026)")
    web = {"itemKey": "W1W1W1W1", "title": "Fuzz Face", "date": "2026", "creators": [], "attachments": [],
           "publicationTitle": "Wikipedia, la enciclopedia libre"}
    assert make_stem(web) == "wikipedia-2026-fuzz-face"
    assert apa7(web) == "Wikipedia, la enciclopedia libre. (2026). Fuzz Face."
    assert is_known(item, {"baudrillard1981simulacra"}, set()) and is_known(item, set(), {"AB12CD34"})
    assert is_known(slides, set(), {"P1P1P1P1"}) and not is_known(web, {"other"}, {"AB12CD34"})
    print("self-test OK")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--export", type=Path, help="Better BibTeX JSON export (default: rag.toml [zotero] export_path)")
    ap.add_argument("--collection", default="", help="only the items of this Zotero collection")
    ap.add_argument("--live", action="store_true", help="write stubs, ledger, and log (default: dry run)")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        self_test()
        sys.exit(0)
    export = args.export or Path(U.load_config().get("zotero", {}).get("export_path", ""))
    if not export or not export.is_file():
        sys.exit("No export file: pass --export or set [zotero] export_path in settings/core/rag.toml")
    sync(export, args.live, args.collection)
