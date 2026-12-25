"""Akira MCP server: search and read the vault and the original documents behind it.

For Claude Code, LM Studio's chat (its mcp.json) or any other MCP client.
The ONLY write path is save_query -> <vault>/queries/. Everything else is read-only by construction.
Without LM Studio's server running it still searches, by exact words only.
"""
import re
from datetime import date
from pathlib import Path

from mcp.server.fastmcp import FastMCP

import rag_search as S
import rag_utils as U

_CFG = None


def _cfg():
    global _CFG
    if _CFG is None:
        _CFG = U.load_config()
    return _CFG


def _search_akira(query: str, query_es: str = "", source: str = "", k: int = 6) -> str:
    cfg, k = _cfg(), max(1, min(int(k), 15))
    out = []
    if not source:
        out.append("NOTES (summaries written for the vault)")
        for d in S.search(query, cfg, k=k):
            stub = "  [STUB: limited evidence]" if d["status"] == "stub" else ""
            out.append(f"\n[{d['path']}] {d['type']}, section: {d['section']}{stub}\n{d['text']}")
    out.append("\nORIGINALS (exact text of the documents; automatic captions and scans can have small errors)")
    found = S.search_originals(query, cfg, k=k, also=query_es, stem=source.strip())
    for d in found:
        out.append(f"\n[{d['stem']}, {d['loc'] or 'no page marks'}] {d['title']}\n{d['text']}")
    if source and not found:
        out.append(f"No original indexed for {source!r}. Use the stem of a page in sources/.")
    return "\n".join(out)


def _read_page(stem: str) -> str:
    con = U.open_db(_cfg())
    row = con.execute("SELECT path FROM pages WHERE stem=?", (stem.strip(),)).fetchone()
    if not row:
        return f"Page not found in index: {stem!r}. Use search_akira to find valid stems."
    return (U.resolve_vault_path(_cfg()) / row[0]).read_text(encoding="utf-8", errors="replace")


def _what_links_here(stem: str) -> str:
    n = S.neighbors(stem.strip(), _cfg())
    if not n["inbound"] and not n["outbound"]:
        return f"No graph edges found for {stem!r}."
    lines = [f"Links for {stem}:"]
    for d in n["inbound"]:
        lines.append(f"  <- {d['stem']}  ({d['relation']})")
    for d in n["outbound"]:
        lines.append(f"  -> {d['stem']}  ({d['relation']})")
    return "\n".join(lines)


def _save_query(question: str, answer_summary: str, related_stems: list[str] | str) -> str:
    if isinstance(related_stems, str):
        # small local models often pass the array as one comma-joined string
        related_stems = [s for s in re.split(r"[,;\n]", related_stems) if s.strip()]
    cfg = _cfg()
    vault = U.resolve_vault_path(cfg)
    qdir = vault / "queries"
    qdir.mkdir(exist_ok=True)

    con = U.open_db(cfg)
    valid, dropped = [], []
    for stem in related_stems:
        stem = stem.strip()
        if con.execute("SELECT 1 FROM pages WHERE stem=?", (stem,)).fetchone():
            valid.append(stem)
        else:
            dropped.append(stem)

    slug = U.slugify(question) or "untitled-query"
    today = date.today().isoformat()
    path = qdir / f"{today}-{slug}.md"
    n = 2
    while path.exists():
        path = qdir / f"{today}-{slug}-{n}.md"
        n += 1
    if path.resolve().parent != qdir.resolve():
        return "REFUSED: computed path escapes queries/."

    links = "\n".join(f"- [[{s}]]" for s in valid) or "- (none)"
    related = "[" + ", ".join(valid) + "]"
    path.write_text(
        f"---\ntype: query\ncategory: query\ncreated: {today}\nrelated: {related}\n---\n\n"
        f"# {question.strip()}\n\n{answer_summary.strip()}\n\n## Sources used\n{links}\n",
        encoding="utf-8", newline="\n")
    msg = f"Saved query page: queries/{path.name}"
    if dropped:
        msg += f" (dropped unknown stems, not written: {', '.join(dropped)})"
    return msg


def _read_original(stem: str, start: str = "", max_chars: int = 20000) -> str:
    row = U.open_db(_cfg()).execute("SELECT file, text FROM originals WHERE stem=?", (stem.strip(),)).fetchone()
    if not row:
        return f"No original indexed for {stem!r}. Use the stem of a page in sources/."
    file, text = row
    at = 0
    if start.strip():
        video = re.match(r"video (\d{3})(?:, (.*))?", start.strip())
        if video:
            at = text.find(f"## {video.group(1)} ")
            at = text.find(f"[{video.group(2)}]", at) if at >= 0 and video.group(2) else at
        else:
            at = text.find(f"[{start.strip()}]")
        if at < 0:
            return f"{stem} has no mark {start!r}. Marks look like 'p. 12', 'slide 3', '4:05' or 'video 012, 1:00'."
    piece = text[at:at + max(1000, min(int(max_chars), 60000))]
    left = len(text) - at - len(piece)
    more = f"\n\n[{left} more characters. Continue from the last mark above.]" if left > 0 else ""
    return f"Original: {file}\n\n{piece}{more}"


mcp = FastMCP("akira")


@mcp.tool()
def search_akira(query: str, query_es: str = "", source: str = "", k: int = 6) -> str:
    """Search the user's knowledge vault: notes on concepts, people, sources, topics and the user's own projects, plus exact
    passages of the original books, papers, slides and videos with their page or minute.
    query: a full question or phrase, better in English (Spanish works too); one word finds that exact word.
    query_es: the same in Spanish, because many originals are in Spanish. source: a source's stem, to search only inside that document.
    Cite the page path, or the stem with its page or minute."""
    return _search_akira(query, query_es, source, k)


@mcp.tool()
def read_page(stem: str) -> str:
    """Read the full text of one Akira page by its stem (e.g. 'posthumanism',
    'rosi-braidotti'). Use after search_akira when a passage needs more context."""
    return _read_page(stem)


@mcp.tool()
def what_links_here(stem: str) -> str:
    """Show the graph neighbors of an Akira page: which pages link to it and
    which pages it links out to, with relation types."""
    return _what_links_here(stem)


@mcp.tool()
def read_original(stem: str, start: str = "", max_chars: int = 20000) -> str:
    """Read the original document behind a source page, from a mark given by search_akira: 'p. 12', 'slide 3', '4:05'
    or 'video 012, 1:00' (empty = the beginning). Use it to see a passage in context or to read a chapter."""
    return _read_original(stem, start, max_chars)


@mcp.tool()
def save_query(question: str, answer_summary: str, related_stems: list[str] | str) -> str:
    """Save a question and its answer as a page of the vault. ONLY when the user asks to keep it.
    answer_summary: 2-4 sentences. related_stems: the pages the answer drew on."""
    return _save_query(question, answer_summary, related_stems)


if __name__ == "__main__":
    mcp.run()
