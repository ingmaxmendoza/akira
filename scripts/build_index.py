"""Regenerate akira/indexes/index.md: every vault page, grouped by category, sorted by stem.

Run after a content batch (AKIRA-V3 reindex discipline), next to find_missing_pages.py and
rag_index.py --live. Archived pages (status: archived) are left out. `--selftest` checks the parser.
"""
import re
import sys
from datetime import date
from pathlib import Path

VAULT = Path(__file__).parent.parent / "akira"
OUT = VAULT / "indexes" / "index.md"
SKIP_DIRS = {".obsidian", "indexes", "templates"}  # match find_missing_pages.py / rag_index.py
SECTIONS = [  # (heading, folder relative to the vault)
    ("Topics", "topics"),
    ("Concepts", "concepts"),
    ("People", "entities/people"),
    ("Organizations", "entities/organizations"),
    ("Places", "entities/places"),
    ("Exhibitions", "entities/exhibitions"),
    ("Projects", "projects"),
    ("Sources", "sources"),
    ("Notes", "notes"),
    ("Queries", "queries"),
]


def frontmatter(text):
    """Return the frontmatter as {key: raw value} (flat keys only, enough for title/status)."""
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
    if not m:
        return {}
    return {k: v.strip().strip("\"'") for k, v in re.findall(r"^([\w-]+):[ \t]*(.*)$", m.group(1), re.M)}


def build(vault=VAULT, today=None):
    groups = {h: [] for h, _ in SECTIONS}
    groups["Other"] = []  # nothing gets silently dropped if a new folder appears
    for f in vault.rglob("*.md"):
        rel = f.relative_to(vault)
        if any(p in SKIP_DIRS or p.startswith(".") for p in rel.parts[:-1]):
            continue
        fm = frontmatter(f.read_text(encoding="utf-8", errors="ignore"))
        if fm.get("status") == "archived":
            continue
        folder = rel.parent.as_posix()
        heading = next((h for h, d in SECTIONS if folder == d or folder.startswith(d + "/")), "Other")  # projects/<project>/ holds subpages
        groups[heading].append((f.stem, fm.get("title") or f.stem))
    total = sum(len(v) for v in groups.values())
    today = today or date.today().isoformat()
    out = ["---", "title: Vault Index", "type: index", "tags: [index]", f"last_updated: {today}", "---",
           "# Vault Index", "", f"_{total} pages · generated {today} by scripts/build_index.py_", ""]
    for heading, pages in groups.items():
        if not pages:
            continue
        out += [f"## {heading} ({len(pages)})", ""]
        out += [f"- [[{stem}|{title}]]" for stem, title in sorted(pages)]
        out.append("")
    return "\n".join(out), total


def selftest():
    import tempfile
    assert frontmatter('---\ntitle: "A: B"\nstatus: archived\n---\nbody') == {"title": "A: B", "status": "archived"}
    assert frontmatter("no frontmatter") == {}
    with tempfile.TemporaryDirectory() as d:
        v = Path(d)
        for path, text in {
            "projects/b.md": "---\ntitle: Bee\n---\n",
            "projects/a.md": "---\ntitle: Ay\n---\n",
            "projects/a/a-part.md": "---\ntitle: Ay part\n---\n",
            "projects/old.md": "---\ntitle: Old\nstatus: archived\n---\n",
            "templates/project.md": "---\ntitle: T\n---\n",
            "weird/x.md": "no fm",
        }.items():
            (v / path).parent.mkdir(parents=True, exist_ok=True)
            (v / path).write_text(text, encoding="utf-8")
        md, total = build(v, today="2026-01-01")
        assert total == 4, total  # archived and template pages excluded
        assert "## Projects (3)\n\n- [[a|Ay]]\n- [[a-part|Ay part]]\n- [[b|Bee]]" in md
        assert "## Other (1)\n\n- [[x|x]]" in md
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        md, total = build()
        OUT.write_text(md, encoding="utf-8")
        print(f"{total} pages -> {OUT}")
