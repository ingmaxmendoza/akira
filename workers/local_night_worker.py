"""Local night worker: fills Akira source pages using a local LM Studio
model instead of a Claude Code session. Companion to night_worker.py - no
Claude account/usage-limit involved, runs fully offline against whatever
chat model LM Studio has loaded.

Only handles pages with extractable text (pdftotext/pymupdf/.zotero-ft-cache
or HTML). Image-only PDFs needing visual reading are skipped and left for
night_worker.py (Claude Code can Read PDF pages as images; this script does
not, since it goes through the plain /v1/chat/completions text endpoint -
wiring qwen3-vl for that is a possible upgrade, not done here).

Safe to run at the same time as night_worker.py: both claim a page via
worker_common before starting it, so they never redo each other's work.

Stop with Ctrl+C or by creating a file named STOP_LOCAL next to this script
(kept separate from night_worker.py's STOP file on purpose).
"""
import datetime
import json
import pathlib
import re
import subprocess
import sys
import time
import tomllib
import unicodedata
import urllib.request

import worker_common as W

AKIRA = pathlib.Path(__file__).resolve().parent.parent  # workers/ -> repo root
LOGS = AKIRA / "logs"
LOGS.mkdir(exist_ok=True)
STOP = AKIRA / "STOP_LOCAL"
LOG = LOGS / "local_night_worker.log"
# ponytail: vault-relative. The old value ("source-drafts", "sources-zotero") named
# folders that do not exist here, so next_claimed_page() always returned None and
# the worker exited reporting "all pages done" without ever reading a page.
ROOTS = ["akira/sources", "akira/source-drafts", "akira/sources-zotero",
         "source-drafts", "sources-zotero"]
ZOTERO_STORAGE = pathlib.Path(tomllib.loads(
    (AKIRA / "settings" / "core" / "rag.toml").read_text(encoding="utf8"))["zotero"]["storage_path"])
LM_BASE = "http://127.0.0.1:1234/v1"
MAX_SOURCE_CHARS = 45000  # ponytail: crude context cap; raise if the loaded model's window allows more
PAUSE_BETWEEN_PAGES = 5  # seconds
# ponytail: 0.2, NOT greedy. 0.0 is reproducible (byte-identical with
# --parallel 1) but measurably terser: the same paper gave 4 concrete specifics
# at 0.0 and 90 at 0.2. Richness beats reproducibility here, and trim_key_ideas()
# handles the padding that 0.2 brings. Set 0.0 if you need identical reruns.
TEMPERATURE = 0.2
# ponytail: OFF by default, and the reason is measured. The idea was to have the
# model entail every Summary bullet against its own passage - the only check that could
# in principle see a REVERSED claim, since every token of one is genuinely
# present. In its one real trial it passed a page whose Summary bullets said Zacatecas
# 0.42 (source: 0.24), Nuevo Leon 18.77 (source: Chihuahua) and Noruega for
# Mexico: 4 false claims, 0 flagged. The verifier is the same 24B model that
# wrote the errors, and it does not catch them. It doubles runtime for no
# measured benefit, so it stays off until a stronger verifier is available -
# the code is kept because the harness is the reusable part, not the model.
VERIFY_CLAIMS = False


def log(msg):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} | {msg}"
    print(line)
    with open(LOG, "a", encoding="utf8") as f:
        f.write(line + "\n")


# --- LM Studio calls, same shape as lm.py ---

def pick_model():
    # ponytail: prefer whatever is actually loaded; list order picked the wrong
    # model when several chat models are installed. Falls back to old behaviour.
    with urllib.request.urlopen(f"{LM_BASE.replace('/v1', '')}/api/v0/models", timeout=10) as r:
        models = [m for m in json.load(r)["data"] if "embed" not in m["id"]]
    loaded = [m["id"] for m in models if m.get("state") == "loaded"]
    return loaded[0] if loaded else models[0]["id"]


def ask(prompt, system=None, timeout=None):  # ponytail: no timeout - slow local
    # models on partial GPU offload legitimately take >15min on big prompts.
    messages = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
    body = json.dumps({"model": pick_model(), "messages": messages, "temperature": TEMPERATURE}).encode()
    req = urllib.request.Request(f"{LM_BASE}/chat/completions", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["choices"][0]["message"]["content"]


# --- page selection, same logic as night_worker.py ---

def has_todo(path: pathlib.Path) -> bool:
    return "TODO" in path.read_text(encoding="utf8", errors="ignore")


def next_claimed_page(skip):
    roots = [AKIRA / r for r in ROOTS if (AKIRA / r).is_dir()]
    if not roots:
        log(f"no source root found under {AKIRA} - looked for: {', '.join(ROOTS)}")
        return None
    for root in roots:
        for p in sorted(root.rglob("*.md")):
            if p in skip or not has_todo(p):
                continue
            if W.claim(p.stem):
                return p
    return None


def frontmatter_field(text, key):
    m = re.search(rf"^{key}:\s*(.+)$", text, re.MULTILINE)
    return m.group(1).strip().strip('"') if m else None


# --- text extraction, per SOURCES.md/FILL-SOURCES.md order (minus visual read) ---

HTML_DROP = ("script", "style", "noscript", "svg", "head", "nav", "footer",
             "iframe", "template")
HTML_BLOCK = ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6",
              "article", "section", "blockquote", "td", "figcaption")


def extract_html(raw):
    """Structure-preserving HTML text.

    ponytail: the old one-liner (`re.sub("<[^>]+>", " ")`) kept the contents of
    <script>/<style> and collapsed every block boundary, so ~30 separate posts in
    a social snapshot became one soup and the model produced 7 specifics where
    the reference page had 44. Block boundaries are what make separable items
    separable.
    """
    try:
        from bs4 import BeautifulSoup
    except Exception:                       # stdlib fallback, still better than one regex
        raw = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", raw)
        raw = re.sub(r"(?i)<(%s)\b[^>]*>" % "|".join(HTML_BLOCK), "\n", raw)
        raw = re.sub(r"<[^>]+>", " ", raw)
        import html as _html
        return re.sub(r"\n{3,}", "\n\n", _html.unescape(raw))

    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(list(HTML_DROP)):
        tag.decompose()
    for tag in soup.find_all(list(HTML_BLOCK)):
        tag.insert_before("\n")
        tag.insert_after("\n")
    # keep alt text and datetimes - a snapshot's dates often live in attributes
    for tag in soup.find_all(attrs={"datetime": True}):
        tag.insert_after(f" [{tag.get('datetime')}] ")
    for tag in soup.find_all("img", alt=True):
        if len(tag["alt"].strip()) > 12:
            tag.insert_after(f" [image: {tag['alt'].strip()}] ")
    text = soup.get_text()
    lines = [re.sub(r"[ \t ]+", " ", l).strip() for l in text.splitlines()]
    out, prev = [], None
    for l in lines:                          # collapse blanks and repeated boilerplate
        if not l:
            if out and out[-1] != "":
                out.append("")
            continue
        if l != prev:
            out.append(l)
        prev = l
    return "\n".join(out).strip()


def extract_text(page_text):
    zkey = frontmatter_field(page_text, "zotero-key")
    if zkey and zkey != "PENDING":
        cache = ZOTERO_STORAGE / zkey / ".zotero-ft-cache"
        if cache.is_file():
            text = cache.read_text(encoding="utf8", errors="ignore")
            if text.strip():
                return text

    attachment = frontmatter_field(page_text, "attachment")
    if not attachment:
        return None
    path = pathlib.Path(attachment.split(" | ")[0].strip())
    if not path.exists():
        return None

    if path.suffix.lower() == ".pdf":
        try:
            # ponytail: NO -layout. It preserves visual columns and destroys
            # reading order, fusing adjacent columns into sentences that never
            # existed - measured: "most successful [of evidence due to the
            # inconsistency of results low] these was conducted in greece". The
            # local model read those literally and misattributed five claims.
            # Plain mode follows reading order; tables linearise row by row.
            out = subprocess.run(["pdftotext", str(path), "-"],
                                  capture_output=True, timeout=120, text=True, errors="ignore")
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout
        except Exception:
            pass
        try:
            import fitz  # pymupdf
            doc = fitz.open(path)
            text = "\n".join(p.get_text() for p in doc)
            if text.strip():
                return text
        except Exception:
            pass
        return None  # image-only or unreadable -> leave for the Claude/visual worker

    if path.suffix.lower() in (".html", ".htm"):
        return extract_html(path.read_text(encoding="utf8", errors="ignore"))

    if path.suffix.lower() == ".pptx":
        # ponytail: 13 vault sources are decks; without this they skip silently.
        try:
            from pptx import Presentation
            out = []
            for i, slide in enumerate(Presentation(str(path)).slides, 1):
                bits = [sh.text_frame.text.strip() for sh in slide.shapes
                        if sh.has_text_frame and sh.text_frame.text.strip()]
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                    bits.append("[notes] " + slide.notes_slide.notes_text_frame.text.strip())
                if bits:
                    out.append(f"[slide {i}]\n" + "\n".join(bits))
            text = "\n\n".join(out)
            return text if text.strip() else None
        except Exception:
            return None

    return None


SYSTEM_PROMPT = (
    "You fill in Akira vault source pages per MD/STYLE-GUIDE.md. "
    "Quality bar: Summary bullets are 3-8 specific, citable claims in your own words "
    "(never chapter summaries or 'discusses X'); Quotations are 0-5, page-referenced "
    "where the source has pages, omit the section if nothing is quotable; "
    "See also names >=2 real links this source supports/extends/contradicts. "
    "Never invent facts, quotes, or page numbers not present in the source text. "
    "A shorter honest page beats a padded one. "
    "Prefer concrete detail over paraphrase: names, figures, dates, species, "
    "statutes, prices, place names as the source states them. A bullet with no "
    "specific detail in it is a failed bullet. Write about the subject in a neutral "
    "tone: never mention the vault, the page or how the text was read."
)

# ponytail: the quality bar above says nothing about page SHAPE; local models
# silently drop the H1, the summary and the wikilinks without it.
SHAPE_RULES = (
    "- Keep EVERY frontmatter field that was there (only delete 'status:').\n"
    "- After the frontmatter, emit '# <title>' and then the lead, before '## Summary': "
    "one paragraph of 30-120 words. Its first sentence defines the source with the "
    "title in bold italics: '***Title*** is a <year> <kind of work> by <author> that "
    "<main point>.'\n"
    "- Summary: 5-8 bullets of 50 words or less, each carrying at least one concrete "
    "specific (number, name, date, statute, species, price) drawn from the source, "
    "and its page in parentheses when the notes give it.\n"
    "- Quotations: use markdown blockquotes ('> \"...\"'), never '-' bullets. Omit the "
    "whole section if nothing is quotable.\n"
    "- See also: 3-5 bullets. Each names one [[wikilink]] from the linkable "
    "list and says what THIS source does to it - grounds, extends, complicates or "
    "contradicts - not merely that they are related. At least 2 distinct "
    "wikilinks. Plain prose links are invalid.\n"
    "- Wikilink the topic and the sibling sources you were given wherever the "
    "text genuinely touches them; a page with only the bare minimum of links is a "
    "weak page.\n"
)


CHUNK_CHARS = 8000      # ~2k tokens: small enough that the model stays grounded
CHUNK_OVERLAP = 400     # so a claim spanning a boundary survives in one piece

DIGEST_SYS = (
    "You extract, you do not summarize. Report only what the given section of "
    "text literally states. Copy quotes character-for-character from the text - "
    "never reword, never compose a quote. If the section is boilerplate "
    "(references, headers, page furniture), say exactly: NOTHING."
)


# (?:\n|\s{2,}) because two-column PDF extraction leaves the heading trailing on
# another line: '...ons                    References\n'
def paginate(text):
    """Tag page breaks as '[p. N]' using the PDF's PRINTED page numbers.

    ponytail: reference pages cite 'p. 213', not 'p. 3' - an offprint starts
    mid-journal. pdftotext marks page breaks with form feeds; the printed number
    is inferred from a lone integer at the head or foot of a page, and pages are
    numbered from there. Falls back to sequence numbers if none is found.
    """
    if "\f" not in text:
        return text
    pages = text.split("\f")
    offset = None
    for i, pg in enumerate(pages):
        lines = [l.strip() for l in pg.splitlines() if l.strip()]
        for cand in (lines[:2] + lines[-2:]) if lines else []:
            m = re.fullmatch(r"(\d{1,4})", cand)
            if m and 1 <= int(m.group(1)) <= 5000:
                offset = int(m.group(1)) - i
                break
        if offset is not None:
            break
    if offset is None:
        offset = 1
    return "".join(f"\n[p. {i + offset}]\n{pg}" for i, pg in enumerate(pages))


REF_HEADING = re.compile(
    r"(?:\n|[ \t]{2,})(references|bibliography|referencias|bibliograf[ií]a|"
    r"works cited|literature cited|reference list)[ \t]*:?[ \t]*\n",
    re.IGNORECASE)


def strip_references(text, min_frac=0.40):
    """Cut the bibliography off the end of an academic source.

    ponytail: measured - 4 of 10 chunks of one paper were reference lists, which
    the model 'extracted' as findings and garbled. Only cuts at a heading found
    in the last 60% of the document, so a body mention of 'References' is safe.
    """
    cut = None
    for m in REF_HEADING.finditer(text):
        if m.start() >= len(text) * min_frac:
            cut = m.start()
    return text[:cut] if cut else text


def _filter_digest(part, chunk):
    """Drop fabricated QUOTE lines and instruction echo from one chunk digest."""
    src = _norm_for_match(chunk)
    out = []
    for ln in part.splitlines():
        if re.match(r"\s*[-*]?\s*\d+\s*-\s*\d+\s+bullets\s*:?\s*$", ln, re.I):
            continue                                    # echoed instruction
        m = re.match(r"\s*[-*]?\s*QUOTE:\s*(.+)$", ln, re.I)
        if not m:
            out.append(ln)
            continue
        q = m.group(1).strip(" \"“”`'")
        if len(q.split()) < 4:                          # 'None', 'Not applicable'
            continue
        if _norm_for_match(q) in src:                   # verified against ITS chunk
            out.append(f'QUOTE: "{q}"')
        # else: silently dropped - never reaches the page writer
    return "\n".join(l for l in out if l.strip())


def chunk_text(text, size=CHUNK_CHARS, overlap=CHUNK_OVERLAP):
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + size])
        i += size - overlap
    return out


# A heading is either numbered ('2. Educacion vial: ...', 'IV. Discussion') or one
# of the standard section words alone on its line, EN or ES.
# ponytail: the number MUST be followed by a period. Allowing a bare leading
# number matched table cells - '30 horas de practica', '2 dias', '23 minutes of
# MVPA gained per day' - and the last of those displaced 'Discussion' as a real
# chunk's label. A missed heading costs nothing (the chunk keeps the previous
# real one); a false heading mislabels the attribution this whole change exists
# to protect.
SECTION_RE = re.compile(
    r"^(?:"
    r"\d{1,2}(?:\.\d{1,2})*\.\s+\S.*"
    r"|[IVX]{1,5}\.\s+\S.*"
    r"|(?:abstract|introduction|background|methods?|methodology|materials and methods"
    r"|results?|findings|discussion|conclusions?|limitations"
    r"|resumen|introducci[oó]n|antecedentes|metodolog[ií]a|m[eé]todos?"
    r"|resultados?|hallazgos|discusi[oó]n|conclusiones?|limitaciones)"
    r")$", re.IGNORECASE)


def section_headings(text):
    """[(offset, heading)] for lines that read as a section heading.

    ponytail: no outline parsing, no hierarchy. The one rule that earns its keep
    is dropping page furniture - a running head ('VOLUMEN 16 - NUMERO 35', the
    author's name) sits at the top of every page and matches any heading shape.
    A line repeated 3+ times in the document is furniture, not a heading.
    """
    counts = {}
    for ln in text.splitlines():
        s = ln.strip()
        if s:
            counts[s] = counts.get(s, 0) + 1
    out, pos = [], 0
    for ln in text.splitlines(True):
        s = ln.strip()
        if 3 < len(s) <= 90 and counts.get(s, 0) < 3 and SECTION_RE.match(s):
            out.append((pos, s))
        pos += len(ln)
    return out


def section_spans(text):
    """{heading: the text under it} - the real attribution unit.

    ponytail: NOT the 8000-char chunks. Measured: the chunk holding Croatia's
    '70-100 horas' also mentioned the LGMSV somewhere in its 8000 characters, so
    a co-occurrence test on chunks passed the exact claim it was built to catch.
    Chunks are sized for digesting; sections are bounded by meaning, which is
    what attribution needs. Empty when the document has no structure to use.
    """
    heads = section_headings(text)
    if len(heads) < 2:
        return {}
    spans = {}
    for i, (off, h) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(text)
        spans[h[:70]] = text[off:end]
    return spans


def labeled_chunks(text, size=CHUNK_CHARS, overlap=CHUNK_OVERLAP):
    """[(section, chunk)] - every chunk carries the heading it falls under.

    ponytail: this is the attribution fix. A chunk starting mid-section has no
    clue which subject it belongs to, so the model attached Croatia's and
    Australia's driver-training hours - from '2. Educacion vial: un breve
    analisis comparativo internacional' - to Mexican states, because the paper
    as a whole is about Mexico. Measured: '100 horas' sits 12 chars from
    'croacia' and 108 from 'mexic', so NO proximity or token-presence gate can
    separate them after the fact. Labelling the chunk before the model reads it
    is the only point where the distinction still exists.
    """
    heads = section_headings(text)
    out, step = [], size - overlap
    for i, c in enumerate(chunk_text(text, size, overlap)):
        start, sec = i * step, ""
        for off, h in heads:
            if off > start:
                break
            sec = h
        out.append((sec, c))
    return out


# ponytail: digest ONLY sources bigger than one chunk. Measured: digesting a
# 3359-char page compressed it to 465 chars and specifics fell 9 -> 0. The
# extraction pass fixes overload; on a short source there is no overload to fix
# and it just throws detail away. Raw text wins below this line.
DIGEST_MIN_CHARS = CHUNK_CHARS

SOURCE_HINTS = {
    "pdf": ("This is an academic/print document. Capture figures, sample sizes, "
            "statutes, dates, author surnames and page numbers exactly."),
    "html": ("This is a web page or social post. Capture prices, dates, event "
             "names, place names, organisation names, species and handles "
             "exactly as written - these are the specifics such a page carries "
             "instead of statistics."),
    "pptx": ("These are presentation slides. Capture the concrete claims, names, "
             "figures and definitions on each slide, and cite '[slide N]'. "
             "Ignore agenda, attendance and housekeeping slides."),
}


def source_kind(page_text):
    att = (frontmatter_field(page_text, "attachment") or "").strip().strip('"').lower()
    for ext, kind in ((".pdf", "pdf"), (".pptx", "pptx"), (".htm", "html")):
        if att.endswith(ext) or ext in att:
            return kind
    return "html"


def digest_prompt(chunk, n, total, kind="pdf", section=""):
    # ponytail: SOURCE_HINTS and `kind` were threaded through three functions and
    # never used - the per-type guidance MD/LOCAL-PIPELINE.md documents as active
    # had never reached the model. One line, already written and paid for.
    where = f'It falls under the heading: "{section}".\n' if section else ""
    return (
        f"Section {n} of {total} of one source document.\n"
        + where
        + SOURCE_HINTS.get(kind, "") + "\n\n"
        "Report ONLY what THIS section states:\n"
        "- 2-5 bullets, each carrying concrete specifics (numbers, names, dates, "
        "terms, statutes) exactly as written here.\n"
        "- NAME THE SUBJECT of every claim - the country, state, organisation, "
        "study, year or table the text attaches it to - exactly as written here. "
        "Write 'Croatia requires 70-100 hours', never 'requirements are 70-100 "
        "hours'. If this text does not say who or what a figure belongs to, do "
        "not report that figure at all.\n"
        "- If the text carries '[p. N]' markers, end each bullet with '(p. N)' "
        "for the page it came from. Never guess a page number.\n"
        "- Then 0-2 lines beginning 'QUOTE: ' with a sentence copied VERBATIM "
        "from the text below. Copy it exactly; do not paraphrase or improve it. "
        "If nothing is quotable, write no QUOTE line.\n\n"
        f"TEXT:\n---\n{chunk}\n---\n"
    )


def digest_source(source_text, log_fn=None, kind="pdf"):
    """Map-reduce over a long source so no single prompt is large.

    ponytail: the model fabricated 5 of 6 quotes when handed a whole 12k-token
    PDF, and truncation silently dropped 40% of a 74k-char source. Chunking
    fixes both; it costs one request per 8k chars.

    Returns (digest_text, sections) where sections maps 'S1', 'S2'... to the raw
    chunk each note block came from. The map is what makes a claim CHECKABLE
    against its own section instead of the whole document - see
    unverified_figures().
    """
    chunks = labeled_chunks(strip_references(paginate(source_text)))
    parts, sections = [], {}
    for i, (sec, c) in enumerate(chunks, 1):
        if log_fn:
            log_fn(f"    digest chunk {i}/{len(chunks)}" + (f"  [{sec[:50]}]" if sec else ""))
        got = ask(digest_prompt(c, i, len(chunks), kind, sec), system=DIGEST_SYS).strip()
        if got and "NOTHING" not in got[:40].upper():
            got = _filter_digest(got, c)   # quotes verified against this chunk
            if got.strip():
                # ponytail: stamped in code, not asked of the model - the section
                # is known for certain here and the model cannot drop it.
                tag = f"S{i}"
                sections[tag] = c
                head = f"[{tag}]" + (f" {sec}" if sec else "")
                parts.append(head + "\n" + got)
    return "\n\n".join(parts), sections


def build_prompt(page_text, source_text, digest=None, stems=None, stem=None):
    body = digest if digest else source_text[:MAX_SOURCE_CHARS]
    if stems is None:
        stems = candidate_stems(page_text)
        for s in rag_candidates(page_text, source_text, stem=stem):  # relevance
            if s not in stems:
                stems.append(s)
        stems = [s for s in stems if s in vault_stems() and s != stem][:80]
    allowed = ("\nLINKABLE PAGES - the ONLY stems you may put in [[...]]. Copy them\n"
               "exactly. Never invent a stem, never wikilink an author name, a\n"
               "citation, a number or a URL:\n" + ", ".join(stems) + "\n"
               if stems else "")
    label = ("NOTES EXTRACTED FROM THE SOURCE, grouped under the section heading "
             "each came from (each bullet already verified against the text; "
             "QUOTE lines are verbatim)"
             if digest else f"EXTRACTED SOURCE TEXT (truncated to {MAX_SOURCE_CHARS} chars)")
    return (
        "Fill this Akira vault source page draft. Return ONLY the complete "
        "replacement file content (frontmatter + body) - no commentary, no "
        "markdown code fences.\n\n"
        "Rules:\n"
        "- Replace the 'TODO' bullets under Summary / See also with real content.\n"
        "- Delete the 'status:' frontmatter line entirely.\n"
        "- Keep title/tags/other frontmatter fields as-is unless clearly wrong.\n"
        "- No 'TODO' string may remain anywhere in your output.\n"
        "- Use ONLY the material below. Quotes must be copied from QUOTE lines "
        "exactly as given - never invent or reword a quote.\n"
        # ponytail: the last known-real defect. The model wrote Croatia's and
        # Australia's driver-training hours as if they described Mexican states,
        # because the paper is about Mexico and compares other jurisdictions in
        # one section. Every token was genuinely in the document, so no gate
        # downstream can see it - the notes now carry '[from section: ...]' and
        # this rule is what makes the model respect it.
        "- Keep every fact with the subject it belongs to. A figure stated about "
        "one country, state, organisation, study or year must NEVER be presented "
        "as describing another. If the notes attribute something to a different "
        "subject than the one you are writing about, either name that subject "
        "explicitly or leave the claim out.\n"
        # ponytail: an earlier version asked the model to tag each bullet with
        # the note block it used, so the claim could be checked against that
        # block. Measured: it tagged NONE of six bullets and the gate rejected
        # every page. Provenance is computed in unsupported_claims() instead;
        # the prompt only has to state the rule the gate enforces.
        + ("- Every Summary bullet must stand on ONE note block. Do not combine a "
           "figure from one block with a subject from another.\n" if digest else "")
        + SHAPE_RULES + allowed + "\n"
        f"CURRENT PAGE (draft):\n---\n{page_text}\n---\n\n"
        f"{label}:\n---\n{body}\n---\n"
    )


def weak_key_ideas(text):
    """Key-idea bullets carrying no concrete detail at all.

    ponytail: SYSTEM_PROMPT already says "a Summary bullet with no specific detail is a
    failed Summary bullet" - it was stated and never enforced, so a page with ZERO
    specifics passed every gate. A concrete token is a figure or a capitalised
    name; prose-only sources still pass on names alone.
    """
    if "## Summary" not in text:
        return []
    ki = text.split("## Summary")[1].split("\n## ")[0]
    weak = []
    for b in re.findall(r"^- (.+)", ki, re.MULTILINE):
        has_figure = re.search(r"\d", b)
        # a capitalised word that is not merely the sentence's first word
        has_name = re.search(r"\S\s+[A-Z][A-Za-z]{2,}", b)
        if not has_figure and not has_name:
            weak.append(b[:60])
    return weak


def looks_valid(text):
    # ponytail: shape gate, not a quality judge. Local models pass the old checks
    # while emitting 0 wikilinks and generic bullets; these catch that cheaply.
    if not (text.strip().startswith("---")
            and "## Summary" in text
            and "TODO" not in text
            and "status: draft" not in text):
        return False
    if not re.search(r"^# .+", text, re.MULTILINE):        # H1 + summary para
        return False
    if text.count("[[") < 2:                                # graph edges
        return False
    ideas = re.findall(r"^- .+", text.split("## Summary")[1].split("\n## ")[0], re.MULTILINE)
    # spec says 3-8; 10 allows slack. Measured a page with 17 - that is padding,
    # and the spec's own rule is that a shorter honest page beats a padded one.
    if not 5 <= len(ideas) <= 10:
        return False
    if "## Quotations" in text and "\n> " not in text:          # blockquote style
        return False
    # SYSTEM_PROMPT already says a Summary bullet with no specific detail is a failed
    # Summary bullet - it was stated and never enforced, so a page with ZERO specifics
    # passed every gate. Reject when most bullets carry nothing concrete.
    if len(weak_key_ideas(text)) * 2 > len(ideas):
        return False
    return True


def strip_fences(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", text).strip()
    return text


def _norm_for_match(s):
    """Fold accents, hyphenation and whitespace so PDF-extracted text compares."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    # drop punctuation entirely: a truncated quote legitimately turns a trailing
    # comma into a period, and PDF extraction sprinkles hyphens mid-word.
    s = re.sub(r"[^a-z0-9\s]", "", s)
    return " ".join(s.split())


def _quote_spans(text):
    """Strings the page PRESENTS as verbatim quotation.

    ponytail: blockquotes anywhere, plus bullets inside '## Quotations'. Deliberately
    not every "..." span - inline quoted terms in prose ('the term "zoe" means')
    and the apa7 citation in frontmatter are not claimed quotations, and checking
    them rejects almost every page.
    """
    body = text.split("---", 2)[-1] if text.strip().startswith("---") else text
    spans = [m.strip() for m in re.findall(r"^>\s*(.+)$", body, re.MULTILINE)]
    if "## Quotations" in body:
        sec = body.split("## Quotations")[1].split("\n## ")[0]
        spans += [m.strip() for m in re.findall(r"^[-*]\s*(.+)$", sec, re.MULTILINE)]
    out = []
    for q in spans:
        if re.match(r"^[—–]\s*|^--\s*", q):      # '— Author, Title (date)' attribution
            continue
        m = re.search(r"[\"“]([^\"”]{20,})[\"”]", q)   # prefer the quoted portion
        core = m.group(1) if m else re.sub(r"\s*\([^)]*\)\s*$", "", q)
        core = core.strip(' "“”')
        if len(core) >= 30:
            out.append(core)
    return out


def unverified_quotes(text, source_text):
    """Quoted strings that do NOT appear verbatim in the source.

    ponytail: local models fabricate fluent, plausible quotations from long PDFs
    (measured: 5 of 6 invented across two academic sources). Worse, they SPLICE -
    a real heading welded to an invented sentence - so matching a leading window
    is not enough; every ellipsis-separated fragment must be present.
    """
    src = _norm_for_match(source_text)
    bad = []
    for q in _quote_spans(text):
        pieces = re.split(r"\.\.\.|…|\[\.\.\.\]", q)
        frags = [f for f in pieces if len(f.split()) >= 4]
        if not frags:                       # all pieces tiny: judge the longest
            frags = [max(pieces, key=len)]
        if any(_norm_for_match(f) not in src for f in frags):
            bad.append(q[:70])
    return bad


def drop_unverified_quotes(text, source_text):
    """Delete quote blocks that aren't in the source; drop the section if empty.

    ponytail: chunking cut fabrication but didn't end it (~40% of PDF quotes are
    still invented). The spec allows 0 quotes and says to omit the section when
    nothing is quotable, so pruning beats rejecting an otherwise-good page.
    """
    lines = text.splitlines()
    out, dropped, i, section = [], 0, 0, ""
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("## "):
            section = ln
        # a quote group: consecutive '>' lines, or one bullet inside '## Quotations'
        if ln.strip().startswith(">"):
            # one quote per '>' line; only an attribution line ('> - Author, 2023')
            # belongs to the quote above it, so a bad quote can't take a good
            # neighbour down with it.
            g = [lines[i]]; i += 1
            while i < len(lines) and re.match(r"^>\s*[—–]|^>\s*--", lines[i]):
                g.append(lines[i]); i += 1
        elif section.strip() == "## Quotations" and ln.strip().startswith(("-", "*")):
            g = [ln]; i += 1
        else:
            out.append(ln); i += 1
            continue
        blob = "## Quotations\n" + "\n".join(g)
        if _quote_spans(blob) and unverified_quotes(blob, source_text):
            dropped += 1
        else:
            out.extend(g)
    text = "\n".join(out)
    # drop a '## Quotations' heading left with no content
    text = re.sub(r"\n## Quotations\s*\n(?=\n*(##|\Z))", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text), dropped


TAG_RE = re.compile(r"\{(S\d+)\}")


def strip_tags(text):
    """Remove the {S3} provenance tags - they are pipeline scaffolding."""
    return re.sub(r"[ \t]*\{S\d+\}", "", text)


def _claim_text(bullet):
    """A Summary bullet bullet as prose: no tag, no wikilink brackets, no leading '- '."""
    return strip_tags(re.sub(r"\[\[([^\]]+)\]\]", r"\1", bullet)).lstrip("-* ").strip()


def _claim_terms(claim):
    """Capitalised subjects a claim names - countries, laws, states, acronyms."""
    return {w for w in re.findall(r"\b[A-Z][A-Za-zÀ-ÿ]{3,}|\b[A-Z]{2,}\b", claim)}


# ponytail: a range is ONE figure. Splitting '70-100' into '70' and '100' made
# the gate useless - bare '70' substring-matches nearly every section, including
# the '[p. 70]' markers paginate() inserts. '70-100' normalises to '70100',
# which occurs exactly once in the document that produced the bug.
FIG_RE = re.compile(r"\d[\d,\.]*(?:\s*[-–—]\s*\d[\d,\.]*)*")


def _claim_figures(claim):
    out = []
    for n in FIG_RE.findall(claim):
        n = n.strip().rstrip(".,")
        if len(re.sub(r"\D", "", n)) >= 2:
            out.append(n)
    return out


def _figure_in(norm_fig, norm_section):
    """Digit-boundary match, so 2022 does not hit 12022 or a page marker."""
    return re.search(rf"(?<!\d){re.escape(norm_fig)}(?!\d)", norm_section) is not None


def key_idea_bullets(text):
    if "## Summary" not in text:
        return []
    return re.findall(r"^- .+", text.split("## Summary")[1].split("\n## ")[0],
                      re.MULTILINE)


# ponytail: '(p. 67)' is a citation, not a claim. Measured: page references were
# extracted as figures and flagged as misattributed, rejecting a correct page
# twice in one run. Real citations stay on the page; they just are not claims.
PAGE_REF = re.compile(r"\(\s*pp?\.?\s*\d+[^)]*\)|\bpp?\.\s*\d+", re.IGNORECASE)


def _term_matches(term, sentence):
    """Subject match tolerant of the page's language differing from the source.

    ponytail: measured - the model writes 'Croatia' where the Spanish source
    says 'Croacia', and an exact check flagged a perfectly correct claim. Four
    characters is enough to bridge that without matching unrelated words.
    """
    if term in sentence:
        return True
    return len(term) >= 6 and re.search(rf"\b{re.escape(term[:4])}", sentence) is not None


def _sentence_subjects(cased_sentence):
    """Proper-noun subjects named in a source sentence.

    ponytail: the first word counts. A linearised table row IS 'Croacia 70-100
    horas...', so skipping position 0 - the obvious way to avoid sentence-initial
    capitals - blinded the gate to exactly the rows misattribution comes from.
    """
    return {w.strip(".,;:()'`") for w in cased_sentence.split()
            if len(w.strip(".,;:()'`")) >= 4 and w[:1].isupper()}


def _source_sentences(text, min_words=5):
    """Accent-folded sentences, with table labels glued to their own values.

    ponytail: a linearised table puts the subject and the number in separate
    blocks - 'croacia' / '70-100 horas en escuela de manejo'. Judged as separate
    sentences the figure has no subject and every table figure looks
    misattributed. A fragment too short to be a sentence is a label, so it is
    merged into what follows. Measured: this alone removed the only false alarm
    in the case set while keeping all three real misattributions flagged.
    """
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    out, buf = [], None
    for p in re.split(r"(?<=[.;:!?])\s+|\n{2,}", ascii_text):
        cased = " ".join(p.split())
        norm = " ".join(re.sub(r"[^a-z0-9\s]", "", cased.lower()).split())
        if not norm:
            continue
        if buf:
            cased, norm = f"{buf[0]} {cased}".strip(), f"{buf[1]} {norm}".strip()
            buf = None
        if len(norm.split()) < min_words:
            buf = (cased, norm)           # a label, not a unit: carry it forward
            continue
        out.append((cased, norm))
        buf = None
    if buf:
        out.append(buf)
    return out


# ponytail: 'entre 70 y 100 horas' is the same figure as '70-100' and evaded the
# range tokenizer - measured, that exact rephrasing shipped the misattribution a
# third time. Spelled-out ranges are normalised to the hyphenated form.
SPELLED_RANGE = re.compile(
    r"\b(?:entre|between|de|from)\s+(\d[\d,\.]*)\s+(?:y|a|and|to|hasta|-)\s+(\d[\d,\.]*)",
    re.IGNORECASE)


def figure_subject_mismatch(claim, sentences, window=0):
    """Figures whose sentence in the source names none of the claim's subjects.

    ponytail: the tightest attribution unit that still works. Section scope was
    too coarse - measured, a page said 'Nuevo Leon alcanzo 18.77' when the
    source sentence reads 'chihuahua reporto la tasa mas alta con 18.77', and
    both states sit in the same section, so a section-scoped check passed it.
    At sentence scope the subject is unambiguous.

    window=0 (the figure's own sentence) is deliberate. +-1 was measured and
    LETS THE REAL ERRORS THROUGH: the sentence before the 18.77 one happens to
    read 'nuevo leon, sonora y chihuahua presentaron los mayores indices', so a
    one-sentence window supplied the wrong state's name and the claim passed.
    The cost is rejecting claims whose subject sits in the previous sentence -
    acceptable here, because a rejection is a missing page and a false page is
    a cited one.
    """
    claim = SPELLED_RANGE.sub(lambda m: f"{m.group(1)}-{m.group(2)}",
                              PAGE_REF.sub(" ", claim))
    terms = [t for t in (_norm_for_match(x) for x in _claim_terms(claim)) if t]
    if not terms:
        return []
    bad = []
    for f in _claim_figures(claim):
        nf = _norm_for_match(f)
        hits = [i for i, (_, s) in enumerate(sentences) if _figure_in(nf, s)]
        if not hits:
            continue                      # absent entirely: unverified_figures()
        near = {j for i in hits for j in range(i - window, i + window + 1)
                if 0 <= j < len(sentences)}
        if any(_term_matches(t, sentences[j][1]) for j in near for t in terms):
            continue                      # the claim's own subject is right there
        # ponytail: absence of the claim's subject is not enough - the source
        # sentence may simply not repeat it. Flag only when that sentence names
        # a DIFFERENT proper subject, which is what misattribution looks like.
        # Measured: without this, a correct 'walking groups add 30-60 min' was
        # rejected because the sentence split left 'community-based' behind.
        # EVERY occurrence must be attributed elsewhere. One clean occurrence
        # vindicates the claim - measured: '30-60 min a week' appears once in a
        # sentence naming no subject and once beside an author citation, and
        # requiring only *some* rival rejected a perfectly correct claim.
        if all(_sentence_subjects(sentences[i][0]) for i in hits):
            bad.append(f)
    return bad


def unsupported_claims(text, source_text):
    """Summary bullets that fuse a figure from one section onto a subject from another.

    ponytail: THIS is the gate the handoff called impossible. It was right that
    no check works against the WHOLE document - every token of "the 2022 LGMSV
    mandates 70-100 hours" is genuinely in the paper. It becomes decidable per
    attribution unit: '70-100' occurs in exactly one section, the international
    comparison, and that section never says LGMSV. A claim welding the two is
    supported by no single section, and that is the signature of misattribution.

    The rule: for each figure a claim states, at least one section containing
    that figure must also name one of the claim's subjects. A legitimate
    comparison ("Croatia's 70-100 hours against Mexico's framework") passes,
    because the section holding 70-100 does say Croacia.

    Deliberately NOT asked of the model. An earlier version had it tag each
    bullet with its source block; measured, it tagged none of six and the gate
    became a blanket rejector. Provenance is computed, never requested.

    Returns [(section, explanation)]. Inert on documents with no headings.
    """
    if "## Summary" not in text:
        return []
    sentences = _source_sentences(strip_references(source_text))
    if not sentences:
        return []
    bad = []
    for b in key_idea_bullets(text):
        claim = _claim_text(b)
        terms = _claim_terms(claim)
        for f in figure_subject_mismatch(claim, sentences):
            bad.append((f, f"{f} is stated about something other than "
                           f"{', '.join(sorted(terms)[:3])}"))
    return bad


def best_section(claim, norm_sections):
    """The section a claim most plausibly came from, by figure and subject hits.

    ponytail: computed, not asked. Figures weigh more than words because a
    figure is the part a misattributed claim actually borrows.
    """
    figs = [_norm_for_match(f) for f in _claim_figures(claim)]
    terms = [t for t in (_norm_for_match(x) for x in _claim_terms(claim)) if t]
    best, top = None, 0
    for tag, c in norm_sections.items():
        score = 3 * sum(_figure_in(f, c) for f in figs) + sum(t in c for t in terms)
        if score > top:
            best, top = tag, score
    return best


VERIFY_SYS = (
    "You check ONE claim against ONE passage. Reply with exactly one word on the "
    "first line: SUPPORTED or UNSUPPORTED. Then one line starting 'EVIDENCE: ' "
    "quoting the sentence from the passage that decides it.\n"
    "UNSUPPORTED includes all of these, not just invention:\n"
    "- the passage does not state the claim at all;\n"
    "- the claim REVERSES the passage (passage says lowest, claim says highest; "
    "passage says decreased, claim says increased);\n"
    "- the claim attaches a figure or property to the WRONG subject - a "
    "different country, state, law, study or year than the passage attaches it to.\n"
    "Judge only against the passage. Ignore what you know about the world."
)


def verify_claims(text, sections, ask_fn=None, log_fn=None):
    """Ask the model to entail each Summary bullet against its own tagged section.

    ponytail: the mechanical gate cannot see a REVERSED claim - the page said
    Chiapas and Oaxaca report 'higher' rates when the source calls those states
    'las tasas mas bajas'. Every figure was correct and present, so token
    presence proves nothing. Entailment is a judgment, and judgment is the one
    thing this model does badly ON A LONG PROMPT - measured. On one claim
    against one passage the prompt is tiny, which is the regime where it works
    (same reason chunked digests beat whole-document ones).

    One call per Summary bullet, ~8 per page against ~7 for the digest: roughly double
    the cost of a page for a check on every claim it makes.

    Returns [(tag, claim_excerpt)] for claims the model will not support.
    """
    if not sections or "## Summary" not in text:
        return []
    ask_fn = ask_fn or ask
    norm = {tag: _norm_for_match(chunk) for tag, chunk in sections.items()}
    bad = []
    for b in key_idea_bullets(text):
        claim = _claim_text(b)
        if len(claim.split()) < 5:
            continue
        tag = best_section(claim, norm)
        if not tag:
            continue                      # nothing to check it against
        try:
            out = ask_fn(f"PASSAGE:\n---\n{sections[tag]}\n---\n\n"
                         f"CLAIM: {claim}\n\nIs the CLAIM supported by the PASSAGE?",
                         system=VERIFY_SYS)
        except Exception as e:           # never fail a page because a call broke
            if log_fn:
                log_fn(f"    verify call failed, skipping claim: {e}")
            continue
        if "UNSUPPORTED" in out.strip().upper()[:40]:
            bad.append((tag, claim[:70]))
            if log_fn:
                log_fn(f"    UNSUPPORTED by {tag}: {claim[:70]}")
    return bad


def unverified_figures(text, source_text):
    """Numbers asserted in Summary bullets that do not appear in the source at all.

    ponytail: quotes were gated but bare figures were not - and the whole point
    of the specificity push is that a Summary bullet carries a number. A figure absent
    from the source is the cheapest kind of fabrication to catch.
    Presence is not correct attribution: a real number can still be attached to
    the wrong thing. This catches invention, not misreading.
    """
    if "## Summary" not in text:
        return []
    src = _norm_for_match(source_text)
    ki = text.split("## Summary")[1].split("\n## ")[0]
    # ponytail: a wikilink target is a PAGE NAME, not a claim. Measured: a page
    # was rejected for the figure '2015' that existed only inside
    # [[barcenas-2015-movilidad-envejecimiento-monterrey]]. Judge the prose.
    ki = re.sub(r"\[\[[^\]]+\]\]", " ", ki)
    bad = []
    for n in re.findall(r"\d[\d,\.]*", ki):
        n = n.rstrip(".,")
        if len(n) < 2:                      # single digits are too common to judge
            continue
        if _norm_for_match(n) not in src:
            bad.append(n)
    return sorted(set(bad))


def vault_stems():
    """Every stem a [[wikilink]] may legitimately resolve to."""
    return {p.stem for p in (AKIRA / "akira").rglob("*.md")}


RAG_DB = AKIRA / "rag_store" / "akira.sqlite"


def rag_candidates(page_text, source_text, limit=40, stem=None):
    """Stems related to this source, scored from the RAG store. No model calls.

    ponytail: measured - pages with `topics: []` got 60 irrelevant concept stems
    and produced 1 link, failing the >=2 bar. Scoring real pages by tag overlap
    and title-token hits against the source text finds relevant ones instead.
    Falls back to [] if the store is absent - rag_index.py may not have run.
    """
    if not RAG_DB.exists():
        return []
    import sqlite3
    tags = set(re.findall(r"[a-z0-9-]+",
                          (re.search(r"^tags:\s*\[(.*?)\]", page_text, re.MULTILINE)
                           or re.match(r"", "")).group(1) if
                          re.search(r"^tags:\s*\[(.*?)\]", page_text, re.MULTILINE) else ""))
    hay = _norm_for_match(source_text[:60000])
    self_stem = stem or frontmatter_field(page_text, "citekey")
    scored = []
    try:
        con = sqlite3.connect(f"file:{RAG_DB}?mode=ro", uri=True)
        rows = con.execute("select stem, title, tags, type from pages").fetchall()
        con.close()
    except Exception:
        return []
    for stem, title, ptags, ptype in rows:
        if not stem or stem == self_stem:
            continue
        ptagset = set((ptags or "").replace(",", " ").split())
        score = 3 * len(tags & ptagset)
        # a distinctive title token appearing in the source is a real signal
        for tok in {w for w in _norm_for_match(title or "").split() if len(w) > 5}:
            if tok in hay:
                score += 2
        # ponytail: NO blanket bonus for topic/concept. That put [[biopolitics]]
        # and [[agile-scrum]] in a welding report's allow-list, and the model
        # duly linked them: they resolved, and were nonsense. Type only breaks
        # ties between pages that already earned a relevance score.
        if score and ptype in ("topic", "concept"):
            score += 1
        if score >= 2:                      # demand real signal, not a tie-break
            scored.append((score, stem))
    scored.sort(key=lambda r: (-r[0], r[1]))
    return [s for _, s in scored[:limit]]


def candidate_stems(page_text, limit=60):
    """Real stems this page could plausibly link to, for the prompt.

    ponytail: measured - every dry-run rejection was an invented wikilink
    ([[Agamben 2005:43]], [[1]]). The model cannot recall vault stems, so give
    it a shortlist: its own topics, those topics' member sources, and concepts.
    """
    vault = AKIRA / "akira"
    m = re.search(r"^topics:\s*\[(.*?)\]", page_text, re.MULTILINE)
    topics = re.findall(r"[a-z0-9-]+", m.group(1)) if m else []
    out = []
    for t in topics:
        tp = vault / "topics" / f"{t}.md"
        if tp.exists():
            out.append(t)
            out += re.findall(r"\[\[([a-z0-9-]+)(?:\|[^\]]*)?\]\]", tp.read_text(encoding="utf8", errors="ignore"))
    out += [p.stem for p in (vault / "concepts").glob("*.md")]
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s); uniq.append(s)
    return uniq[:limit]


def close_frontmatter(text):
    """Insert the missing closing '---' when the model opened a block and never
    closed it.

    ponytail: measured - Obsidian would swallow the whole body as frontmatter,
    and every downstream repair bails on the malformed shape. The close goes
    before the first line that is not a 'key: value' pair.
    """
    if not text.startswith("---"):
        return text
    lines = text.splitlines()
    for i, ln in enumerate(lines[1:], 1):
        if ln.strip() == "---":
            return text                                  # already closed
        if ln.strip() and not re.match(r"^[A-Za-z0-9_-]+:", ln) and not ln.startswith((" ", "\t", "-")):
            return "\n".join(lines[:i] + ["---", ""] + lines[i:])
    return text


def split_link_runs(text):
    """'[[a],[b]]' -> '[[a]] [[b]]' so malformed runs become visible links.

    ponytail: measured - the model wrote '[[deery-1999],[blows-et-al-2005]]',
    two fabricated citations. The '\\[\\[([^\\]]+)\\]\\]' pattern cannot match that
    shape, so broken_links() did not see them and demote_broken_links() left
    them alone: invented references shipped looking like links. Normalising the
    shape first hands them to the gates that already exist.
    """
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"\[\[([^\[\]]+)\]\s*,\s*\[([^\[\]]+)\]\]", r"[[\1]] [[\2]]", text)
    return text


def drop_duplicate_frontmatter(text):
    """Remove a second frontmatter block the model emitted after the first.

    ponytail: measured - the page came back with two '---' blocks, and the
    second carried a FABRICATED zotero-uri
    ('@santos-domingo-2024-edu-vial-perspectiva-9770826' for a real key of
    '@santos-dominguezEducacionVialPerspectiva'). It passed every gate: not a
    quote, not a figure in Summary bullets, not a wikilink. restore_frontmatter()
    merges keys and never looked for a whole duplicate block.
    """
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end < 0:
        return text
    head, rest = text[:end + 4], text[end + 4:]
    m = re.match(r"\n*(?:[A-Za-z0-9_-]+:[^\n]*\n|[ \t-][^\n]*\n)+---[ \t]*\n?", rest)
    return head + rest[m.end():] if m else text


def ensure_h1(text):
    """Insert '# <title>' after the frontmatter when the model omitted it.

    ponytail: the title is already in frontmatter - regenerating the page to get
    a heading it forgot is absurd when we can just write it.
    """
    if re.search(r"^# .+", text, re.MULTILINE) or not text.strip().startswith("---"):
        return text
    parts = text.split("---")
    if len(parts) < 3:
        return text
    title = frontmatter_field(parts[1], "title")
    if not title:
        return text
    body = "---".join(parts[2:]).lstrip("\n")
    return "---" + parts[1] + "---\n\n# " + title + "\n\n" + body


def has_link(text, stem):
    """[[stem]] or [[stem|Title]]"""
    return f"[[{stem}]]" in text or f"[[{stem}|" in text


def ensure_topic_link(text, page_text, stem=None):
    """Add the page's own topic to See also when the page is under-linked.

    ponytail: added ONLY when the topic page genuinely lists this source, so the
    edge is a verified fact, not filler. Reference pages all carry it; the local
    model often drops it, and a page with <2 links fails the spec bar.
    """
    if text.count("[[") >= 2:
        return text
    m = re.search(r"^topics:\s*\[(.*?)\]", page_text, re.MULTILINE)
    if not m:
        return text

    for topic in re.findall(r"[a-z0-9-]+", m.group(1)):
        tp = AKIRA / "akira" / "topics" / f"{topic}.md"
        if not tp.exists() or has_link(text, topic):
            continue
        if stem and not has_link(tp.read_text(encoding="utf8", errors="ignore"), stem):
            continue        # topic does not actually list this source - skip
        bullet = f"- [[{topic}]]: the topic it belongs to.\n"
        if "## See also" in text:
            head, rest = text.split("## See also", 1)
            return head + "## See also" + rest.rstrip("\n") + "\n" + bullet
        return text.rstrip("\n") + "\n\n## See also\n\n" + bullet
    return add_backlink(text, stem)


def add_backlink(text, stem):
    """Add one page that already links TO this source, if still under-linked.

    ponytail: an existing edge in the RAG graph is a relationship someone (or a
    previous session) actually asserted - not invented relevance. Only used when
    the page would otherwise fail the >=2 link bar.
    """
    if text.count("[[") >= 2 or not stem or not RAG_DB.exists():
        return text
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{RAG_DB}?mode=ro", uri=True)
        rows = [r[0] for r in con.execute(
            "select from_stem from edges where to_stem=? limit 20", (stem,))]
        con.close()
    except Exception:
        return text
    stems = vault_stems()
    for src in rows:
        if src != stem and src in stems and not has_link(text, src):
            bullet = f"- [[{src}]]: cites this work.\n"
            if "## See also" in text:
                head, rest = text.split("## See also", 1)
                return head + "## See also" + rest.rstrip("\n") + "\n" + bullet
            return text.rstrip("\n") + "\n\n## See also\n\n" + bullet
    return text


PROMPT_LEAK = re.compile(
    r"\s*\(p\.\s*N\)|\s*\[p\.\s*N\]|\s*\[slide\s*N\]|^\s*[-*]?\s*\d+-\d+\s+bullets:?\s*$"
    r"|\s*\(page\s*N\)", re.IGNORECASE | re.MULTILINE)


def strip_prompt_leak(text):
    """Remove placeholders copied verbatim out of the pipeline's own prompts.

    ponytail: measured - '(p. N)' shipped four times in one page and passed every
    gate, because it is neither a bad figure nor a bad link. Anything that is
    literally a template token is deletable, not a reason to reject the page.
    """
    return re.sub(r"\n{3,}", "\n\n", PROMPT_LEAK.sub("", text))


def trim_key_ideas(text, keep=8):
    """Cut a padded Summary bullets list to the `keep` most specific bullets.

    ponytail: at temperature 0.2 the model produced 19 ideas carrying 69 concrete
    specifics - richer than the reference page, but padded past the 3-8 spec.
    Asking it to self-trim failed; ranking by density of concrete detail keeps
    the richness and the shape. Original order is preserved.
    """
    if "## Summary" not in text:
        return text
    head, rest = text.split("## Summary", 1)
    sec, sep, tail = rest.partition("\n## ")
    bullets = re.findall(r"^- .+(?:\n(?![-#]).*)*", sec, re.MULTILINE)
    if len(bullets) <= keep:
        return text

    def density(b):
        return (len(re.findall(r"\d", b))              # figures, dates, pages
                + 2 * len(re.findall(r"\b[A-Z][a-z]{3,}", b))   # named entities
                + len(b) / 400.0)                      # mild length tiebreak

    best = sorted(sorted(bullets, key=density, reverse=True)[:keep], key=bullets.index)
    return head + "## Summary\n\n" + "\n".join(b.rstrip() for b in best) + "\n" + sep + tail


def normalize_quote_style(text):
    """Rewrite '- "..."' bullets inside '## Quotations' as '> "..."' blockquotes.

    ponytail: the model keeps using bullets there despite the shape rule. The
    Page Standard wants blockquotes; converting is deterministic and beats
    discarding an otherwise-good page over punctuation.
    """
    if "## Quotations" not in text:
        return text
    head, rest = text.split("## Quotations", 1)
    sec, sep, tail = rest.partition("\n## ")
    fixed = re.sub(r"^[-*]\s+(.+)$", r"> \1", sec, flags=re.MULTILINE)
    return head + "## Quotations" + fixed + sep + tail


def demote_broken_links(text, stems=None):
    """Unwrap [[links]] that resolve to nothing, keeping the words as prose.

    ponytail: a page is not worth discarding over an invented link - strip the
    brackets and the page stays useful while the graph stays clean.
    """
    stems = vault_stems() if stems is None else stems

    def fix(m):
        target = m.group(1).split("|")[0].strip()
        if target in stems:
            return m.group(0)
        return m.group(1).split("|")[-1].strip()

    return re.sub(r"\[\[([^\]]+)\]\]", fix, text)


def broken_links(text, stems=None):
    """Wikilink targets that point at no existing page. [[stem|alias]] -> stem."""
    stems = vault_stems() if stems is None else stems
    targets = [m.split("|")[0].strip() for m in re.findall(r"\[\[([^\]]+)\]\]", text)]
    return sorted({t for t in targets if t not in stems})


def restore_frontmatter(new_text, old_text):
    """Re-add frontmatter keys the model silently dropped.

    ponytail: script-first - deterministic merge beats asking the model twice.
    Only 'status: draft' is meant to disappear; everything else is preserved.
    """
    old_has_fm = old_text.count("---") >= 2
    if not new_text.strip().startswith("---") and old_has_fm:
        # ponytail: model emitted a bare body (measured on one PDF). The draft's
        # frontmatter is known-good, so rebuild rather than throw the page away.
        fm = "\n".join(ln for ln in old_text.split("---")[1].splitlines()
                       if not ln.startswith("status:"))
        return "---" + fm.rstrip("\n") + "\n---\n\n" + new_text.lstrip("\n")

    parts = new_text.split("---")
    if len(parts) < 3 or not new_text.strip().startswith("---"):
        return new_text
    new_fm, body = parts[1], "---".join(parts[2:])
    old_fm = old_text.split("---")[1] if old_text.count("---") >= 2 else ""
    have = set(re.findall(r"^([A-Za-z0-9_-]+):", new_fm, re.MULTILINE))
    missing = [ln for ln in old_fm.splitlines()
               if (m := re.match(r"^([A-Za-z0-9_-]+):", ln))
               and m.group(1) not in have
               and not ln.startswith("status:")]
    if missing:
        new_fm = new_fm.rstrip("\n") + "\n" + "\n".join(missing) + "\n"
    return "---" + new_fm + "---" + body


def finalize_page(reply, page_text, source_text, stem=None, sections=None,
                  log_fn=None):
    """Everything between the model's answer and the accept/reject decision.

    Returns (text, report). ponytail: one code path so the dry-run harness and
    the worker can never drift - they diverged once already during testing.

    `sections` (from digest_source) enables per-claim provenance checking. When
    it is absent - short sources that skip the digest - behaviour is unchanged.
    """
    reply = strip_fences(reply)
    reply = close_frontmatter(reply)      # must precede every other repair
    reply = drop_duplicate_frontmatter(reply)   # before keys get merged in
    reply = restore_frontmatter(reply, page_text)
    reply = re.sub(r"^status: (?:draft|stub)\n", "", reply, count=1, flags=re.MULTILINE)   # it is filled now
    reply = split_link_runs(reply)        # before any link gate sees the text
    reply = ensure_h1(reply)
    reply = strip_prompt_leak(reply)
    reply = trim_key_ideas(reply)
    reply = normalize_quote_style(reply)
    reply, dropped = drop_unverified_quotes(reply, source_text)
    invented = broken_links(reply)
    reply = demote_broken_links(reply)
    reply = ensure_topic_link(reply, page_text, stem)

    # provenance is judged BEFORE the tags are stripped - they are scaffolding,
    # never part of the page that gets written
    unsupported = unsupported_claims(reply, source_text)
    # only pay for entailment once the cheap mechanical checks are clean
    refuted = ([] if unsupported or not VERIFY_CLAIMS
               else verify_claims(reply, sections, log_fn=log_fn))
    reply = strip_tags(reply)

    bad_quotes = unverified_quotes(reply, source_text)
    bad_figs = unverified_figures(reply, source_text)
    dead = broken_links(reply)
    shape = looks_valid(reply)
    report = dict(dropped=dropped, demoted=len(invented), invented=invented,
                  shape_ok=shape, bad_quotes=len(bad_quotes), dead=dead,
                  bad_figures=bad_figs, unsupported=unsupported, refuted=refuted,
                  accept=bool(shape and not bad_quotes and not dead
                              and not bad_figs and not unsupported and not refuted))
    return reply, report


def repair_instructions(reply, rep, page_text, stems):
    """Turn a gate rejection into concrete corrective instructions.

    ponytail: the gates already know exactly what is wrong, so the critique is
    deterministic - far more reliable than asking a local model to review itself.
    """
    out = []
    if rep["bad_quotes"]:
        out.append(f"- {rep['bad_quotes']} of your quotes are NOT in the source. "
                   "Delete them. Use only sentences copied verbatim from the notes; "
                   "if none qualify, omit the '## Quotations' section entirely.")
    if rep.get("bad_figures"):
        out.append(f"- These numbers appear nowhere in the source: "
                   f"{', '.join(rep['bad_figures'][:8])}. Remove them or replace "
                   "them with figures actually stated in the notes.")
    if rep["dead"]:
        out.append(f"- These wikilinks do not exist: {', '.join(rep['dead'][:6])}. "
                   "Remove them and use only stems from the linkable list.")
    for tag, claim in rep.get("refuted", [])[:6]:
        out.append(f"- Checked against note block {tag}, this Summary bullet is NOT "
                   f"supported by it: \"{claim}\". The block may say the opposite, "
                   "or attach that fact to a different subject. Rewrite it to say "
                   f"only what {tag} states, or delete it.")
    for tag, what in rep.get("unsupported", [])[:6]:
        if tag == "untagged":
            out.append(f"- This Summary bullet has no {{S#}} tag: \"{what}\". Every "
                       "bullet needs exactly one, naming the note block it came from.")
        else:
            out.append(f"- Summary bullet tagged {{{tag}}} claims '{what}', which is NOT "
                       f"in note block {tag}. Either rewrite the bullet using only "
                       f"what {tag} states, tag it with the block that really "
                       "contains this, or delete the bullet.")
    if not rep["shape_ok"]:
        n_links = reply.count("[[")
        ideas = re.findall(r"^- .+", reply.split("## Summary")[1].split("\n## ")[0],
                           re.MULTILINE) if "## Summary" in reply else []
        if not re.search(r"^# .+", reply, re.MULTILINE):
            out.append("- Missing the '# <title>' heading right after the frontmatter.")
        if n_links < 2:
            out.append(f"- Only {n_links} valid wikilink(s); at least 2 are required. "
                       f"Add See also bullets using these real stems: "
                       f"{', '.join(stems[:12])}.")
        if len(ideas) < 5:
            out.append(f"- Only {len(ideas)} Summary bullets; write 5-8, each with a "
                       "concrete specific from the notes.")
        weak = weak_key_ideas(reply)
        if weak and len(weak) * 2 > len(ideas):
            out.append(f"- {len(weak)} of {len(ideas)} Summary bullets carry no concrete "
                       "detail. Every bullet must name a figure, date, price, "
                       "place, organisation, statute or person from the notes.")
        if len(ideas) > 10:
            out.append(f"- {len(ideas)} Summary bullets is padding; cut to the 5-8 best.")
        if "## Quotations" in reply and "\n> " not in reply:
            out.append("- Quotations must be '> \"...\"' blockquotes, not '-' bullets.")
        if "TODO" in reply:
            out.append("- A 'TODO' string remains; replace it with real content.")
    return "\n".join(out)


def fill_page(page_text, source_text, digest, stem, attempts=2, log_fn=None,
              sections=None):
    """Generate a page, and on rejection re-ask once with the exact failures.

    Returns (best_text, report). ponytail: one extra call recovers pages that
    fail on a single mechanical rule - cheaper than losing the whole page.
    """
    stems = candidate_stems(page_text)
    for s in rag_candidates(page_text, source_text, stem=stem):
        if s not in stems:
            stems.append(s)
    stems = [s for s in stems if s in vault_stems() and s != stem][:80]

    base = build_prompt(page_text, source_text, digest, stems=stems, stem=stem)
    reply, rep = finalize_page(ask(base, system=SYSTEM_PROMPT), page_text,
                               source_text, stem, sections, log_fn)

    for attempt in range(2, attempts + 1):
        if rep["accept"]:
            break
        fixes = repair_instructions(reply, rep, page_text, stems)
        if not fixes:
            break
        if log_fn:
            log_fn(f"    retry {attempt}: {reject_reason(rep)}")
        retry = (base + "\n\nYOUR PREVIOUS ANSWER WAS REJECTED. Fix exactly these "
                 "problems and return the COMPLETE corrected file:\n" + fixes +
                 "\n\nPREVIOUS ANSWER:\n---\n" + reply + "\n---\n")
        new_reply, new_rep = finalize_page(ask(retry, system=SYSTEM_PROMPT),
                                           page_text, source_text, stem, sections,
                                           log_fn)
        # keep the retry only if it is genuinely no worse
        if new_rep["accept"] or (not rep["accept"] and new_rep["shape_ok"]):
            reply, rep = new_reply, new_rep
    return reply, rep


def reject_reason(rep):
    return ", ".join(filter(None, [
        "" if rep["shape_ok"] else "shape",
        "" if not rep["bad_quotes"] else f"{rep['bad_quotes']} unverifiable quote(s)",
        "" if not rep["dead"] else f"broken links {rep['dead'][:3]}",
        "" if not rep.get("bad_figures") else
        f"figures not in source {rep['bad_figures'][:4]}",
        "" if not rep.get("unsupported") else
        f"{len(rep['unsupported'])} claim(s) unsupported by their own section "
        f"{[f'{t}:{w}' for t, w in rep['unsupported'][:3]]}",
        "" if not rep.get("refuted") else
        f"{len(rep['refuted'])} claim(s) refuted by their own section "
        f"{[t for t, _ in rep['refuted'][:3]]}"])) or "unknown"


def main():
    # ponytail: this loop used to run at module scope, so `import
    # local_night_worker` STARTED THE WORKER. Only the presence of STOP_LOCAL
    # stopped it - and the documented first step of a real run is to delete
    # STOP_LOCAL. dryrun_local.py and test_local_gates.py both import this
    # module and both claim to write nothing to the vault; without this guard
    # that claim was false the moment STOP_LOCAL was removed.
    n = 0
    skip = set()  # pages this run couldn't extract text for or that failed sanity - don't loop forever
    while not STOP.exists():
        page = next_claimed_page(skip)
        if page is None:
            STOP.write_text("all pages done, or all remaining need visual/Claude reading\n")
            break

        n += 1
        rel = page.relative_to(AKIRA)
        page_text = page.read_text(encoding="utf8", errors="ignore")
        log(f"[{n}] {rel} - extracting text")

        try:
            source_text = extract_text(page_text)
            if not source_text or len(source_text.strip()) < 200:
                log(f"[{n}] {rel} - no usable text (image-only PDF or missing attachment) - skipping for this run")
                skip.add(page)
                continue

            try:
                digest, sections = None, None
                if len(source_text) > DIGEST_MIN_CHARS:
                    log(f"[{n}] {rel} - {len(source_text)} chars, digesting in "
                        f"{len(chunk_text(source_text))} chunks")
                    digest, sections = digest_source(source_text, log_fn=log,
                                                     kind=source_kind(page_text))
                reply, rep = fill_page(page_text, source_text, digest,
                                       page.stem, attempts=2, log_fn=log,
                                       sections=sections)
            except Exception as e:
                log(f"[{n}] {rel} - LM Studio call failed: {e} - skipping for this run")
                skip.add(page)
                time.sleep(PAUSE_BETWEEN_PAGES)
                continue

            if rep["dropped"]:
                log(f"[{n}] {rel} - dropped {rep['dropped']} unverifiable quote(s)")
            if rep["demoted"]:
                log(f"[{n}] {rel} - demoted {rep['demoted']} invented link(s): {rep['invented'][:4]}")

            if not rep["accept"]:
                log(f"[{n}] {rel} - REJECTED ({reject_reason(rep)}), file left untouched")
                skip.add(page)
                continue

            page.write_text(reply, encoding="utf8")
            log(f"[{n}] {rel} - DONE")
        finally:
            W.release(page.stem)
        time.sleep(PAUSE_BETWEEN_PAGES)

    log(f"local night worker done: {n} pages attempted, "
        f"stop={'STOP_LOCAL file' if STOP.exists() else 'loop ended'}")


if __name__ == "__main__":
    main()
