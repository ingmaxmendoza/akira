"""Audit vault pages against MD/STYLE-GUIDE.md.

    python scripts/audit_page_quality.py [--dir concepts | --page hyperreality] [--self-test]

Read-only; a full or --dir run writes the tiered worklist to
settings/pending/prompts/quality-worklist.md (a report, not a vault mutation).
--page prints one page and writes nothing.

fail-hard: the format is broken (no frontmatter, no lead, old or missing sections,
           a note marker without its note, Spanish text without lang: es).
fail-soft: the format is right but the writing does not follow the guide yet.
stub:      frontmatter status: stub (legal, counted).
"""
import argparse
import functools
import re
import sys
from collections import Counter
from pathlib import Path

from rag_utils import WIKILINK_RE, load_config, open_db, parse_frontmatter, repo_root, resolve_vault_path

VAULT = resolve_vault_path(load_config())
OUT = repo_root() / "settings" / "pending" / "prompts" / "quality-worklist.md"

SPANISH_STOPWORDS = {
    "el", "la", "los", "las", "del", "una", "un", "unos", "unas", "que",
    "para", "como", "más", "mas", "según", "segun", "entre", "con", "por",
    "sus", "esta", "este", "estos", "estas", "sobre", "también", "tambien",
    "pero", "muy", "ser", "es", "son", "fue", "fueron", "hacia", "donde",
    "cuando", "porque", "desde", "hasta", "sin", "está", "están", "tiene",
    "tienen", "hay", "años", "año", "través", "cada", "todo", "todos",
}

H2_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)
TYPED_FIELDS = ("topics", "authors", "developed-by", "derived-from")

# Fixed section names. Every other heading is free and names its content.
REQUIRED_SECTIONS = {"exhibition": ["Works"], "source": ["Summary"], "topic": ["Sources"]}
OLD_SECTIONS = {"Key ideas", "Key facts", "Connections", "Cited In", "Quotes"}
LIST_SECTIONS = {"See also", "References", "Works", "Sources", "Subpages", "Quotations"}

LEAD_MIN, LEAD_MAX = 30, {"topic": 150}      # words; 120 for every other kind
BULLET_MAX_WORDS, BULLETS_IN_A_ROW, SAME_LINK_MAX = 50, 8, 2

NOTE_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
NOTE_DEF_RE = re.compile(r"^\[\^([^\]\s]+)\]:", re.M)
DEFINITION_RE = re.compile(r"^(?:(?:the|an?|el|la|los|las)\s+)?\*{2,3}[^*].*?\*{2,3}.*?"
                           r"\b(?:is|are|was|were|es|son|fue|fueron|era|eran)\b", re.I)
VAULT_TALK_RE = re.compile(r"\b(?:(?:the|this) vault(?:'s)?|this (?:page|cluster)|el vault|"
                           r"(?:esta|la presente) página)\b", re.I)
PLACE_RE = re.compile(r"\b(?:pp?\.|págs?\.|slides?|min|section|sección|chapter|ch\.|cap\.|clause|table|art\.)\s*\d|§|\b\d{3,4}[ab]\d|\blessons? \d|\(\d+:\d\d", re.I)


@functools.lru_cache(maxsize=None)
def numbered() -> frozenset:
    """Sources whose original has more than one page, slide or minute mark. A web page has none to cite."""
    try:
        rows = open_db(load_config()).execute("SELECT stem, text FROM originals").fetchall()
    except Exception:   # no store yet (new vault): nothing to ask for
        return frozenset()
    return frozenset(r[0] for r in rows if len(re.findall(r"^\[(?:p\.|slide|\d+:)", r[1], re.M)) > 1)


def words(text: str) -> list[str]:
    text = WIKILINK_RE.sub(lambda m: m.group(1).split("|")[-1], text)
    text = re.sub(r"^#+ .*$", "", text, flags=re.M)
    return re.findall(r"[\wáéíóúñü'-]+", text.lower())


PAGE_TYPE_TO_KIND = {
    "source": "source",
    "concept": "concept",
    "topic": "topic",
    "project": "project",
    "entity/person": "entity",
    "entity/organization": "entity",
    "entity/place": "entity",
    "entity/exhibition": "exhibition",
}


def page_kind(meta: dict) -> str | None:
    kind = PAGE_TYPE_TO_KIND.get(meta.get("type"))
    return "piece" if kind == "concept" and meta.get("exhibition") else kind


def sections_of(body: str) -> list[tuple[str, str]]:
    parts = H2_RE.split(body)
    out = []
    for i in range(1, len(parts), 2):
        out.append((parts[i], parts[i + 1] if i + 1 < len(parts) else ""))
    return out


def style_issues(stem: str, kind: str, lead: str, secs: list[tuple[str, str]]) -> list[str]:
    """What still separates a well-formed page from the style guide."""
    out = []
    names = [n for n, _ in secs]
    prose = "\n".join([lead] + [t for n, t in secs if n not in ("See also", "References")])

    paragraphs = [b for b in re.split(r"\n\s*\n", lead) if b.strip() and not b.strip().startswith("*Limits:")]
    n, top = len(words(paragraphs[0] if paragraphs else "")), LEAD_MAX.get(kind, 120)
    if not DEFINITION_RE.match(WIKILINK_RE.sub("link", lead.strip()[:400])):
        out.append("first sentence is not a definition with the name in bold")
    if len(paragraphs) > 1:
        out.append(f"lead has {len(paragraphs)} paragraphs")
    if not LEAD_MIN <= n <= top:
        out.append(f"lead {n} words ({LEAD_MIN}-{top})")

    unquoted = re.sub(r"^>.*$|\"[^\"\n]*\"|“[^”\n]*”", "", prose, flags=re.M)
    if not stem.startswith("akira") and (talk := VAULT_TALK_RE.findall(unquoted)):
        out.append(f"talks about the vault {len(talk)}x")

    if kind != "topic" and "Overview" in names:
        out.append("Overview still needs real headings")
    if kind != "source" and not any(
            len(words(line)) > 15 for name, text in secs if name not in LIST_SECTIONS
            for line in text.splitlines() if not re.match(r"\s*(?:[-*]\s|[|>#]|\d+\.\s)", line)):
        out.append("body has no paragraphs")

    # quotations are kept exactly, so their length is not ours to fix
    own = "\n".join([lead] + [x for n, x in secs if n not in ("See also", "References", "Quotations")])
    long = sum(len(words(m)) > BULLET_MAX_WORDS for m in re.findall(r"^\s*[-*] .+$", own, re.M))
    if long:
        out.append(f"{long} bullets over {BULLET_MAX_WORDS} words")
    run = most = 0
    for line in "\n#\n".join(t for n, t in secs if n not in LIST_SECTIONS | {"Terms"}).splitlines():
        run = run + 1 if re.match(r"[-*] ", line) else run if not line.strip() or line[0] == " " else 0
        most = max(most, run)
    if most > BULLETS_IN_A_ROW:
        out.append(f"{most} bullets in a row without a heading")

    often = [s for s, c in Counter(m.group(1).strip() for m in WIKILINK_RE.finditer(prose)).items() if c > SAME_LINK_MAX]
    if often:
        out.append(f"linked too often: {', '.join(often)}")

    related = [l for l in dict(secs).get("See also", "").splitlines() if l.startswith("- ")]
    if odd := sum(not re.match(r"- \*?\[\[", l) or len(words(l)) > BULLET_MAX_WORDS for l in related):
        out.append(f"{odd} See also lines are not 'link: a few words'")

    if stars := len(re.findall(r"\[\[[^\]|]+\|[^\]]*\*[^\]]*\]\]", prose)):
        out.append(f"{stars} links with asterisks inside")

    if kind == "source":
        if stem in numbered() and not PLACE_RE.search(prose):
            out.append("no page or place given for any claim")
    elif kind != "project" and "References" not in names:
        out.append("no references")
    return out


def audit(path: Path, all_stems: set) -> tuple[str, list[str]]:
    """Return (tier, issues)."""
    return audit_text(path.stem, path.read_text(encoding="utf-8", errors="ignore"), all_stems)


def audit_text(stem: str, raw: str, all_stems: set) -> tuple[str, list[str]]:
    meta, body = parse_frontmatter(raw)
    kind = page_kind(meta)
    if kind is None:
        return ("pass", []) if meta else ("fail-hard", ["no frontmatter"])
    hard, soft = [], []
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    lead = re.sub(r"^# .*$", "", body.split("\n## ", 1)[0], count=1, flags=re.M).strip()
    secs = sections_of(body)
    names = [n for n, _ in secs]

    toks = words(body)
    ratio = sum(t in SPANISH_STOPWORDS for t in toks) / len(toks) if toks else 0
    if ratio > 0.15 and meta.get("lang") != "es":
        hard.append(f"spanish body ({ratio:.0%} stopwords, no lang: es)")
    if ratio < 0.05 and meta.get("lang") == "es" and kind != "source":   # on sources, lang is the source's language
        soft.append("lang: es but the text is in English")

    if not lead:
        hard.append("no lead before the first section")
    if old := [n for n in names if n in OLD_SECTIONS]:
        hard.append(f"old sections: {', '.join(old)}")
    required = REQUIRED_SECTIONS.get(kind, []) + ([] if kind == "topic" else ["See also"])
    if missing := [s for s in required if s not in names]:
        hard.append(f"missing sections: {', '.join(missing)}")
    closing = [n for n in names if n in ("See also", "References")]
    if closing and (names[-len(closing):] != closing or closing != sorted(closing, reverse=True)):
        hard.append("See also and References must close the page, in that order")
    used, defined = set(NOTE_RE.findall(body)), set(NOTE_DEF_RE.findall(body))
    if used - defined:
        hard.append(f"note markers without a note: {', '.join(sorted(used - defined))}")
    if defined - used:
        soft.append(f"notes never used: {', '.join(sorted(defined - used))}")

    for field in TYPED_FIELDS:
        vals = meta.get(field) or []
        bad = [str(v) for v in ([vals] if isinstance(vals, str) else vals) if str(v).strip() not in all_stems]
        if bad:
            soft.append(f"unresolvable {field}: {', '.join(bad)}")
    soft += style_issues(stem, kind, lead, secs)

    if meta.get("status") == "stub":
        return "stub", hard + soft
    return ("fail-hard" if hard else "fail-soft" if soft else "pass"), hard + soft


def self_test():
    good = ("---\ntype: concept\n---\n\n# Hyperreality\n\n**Hyperreality** is a concept by [[jean-baudrillard|Jean Baudrillard]] "
            + "word " * 30 + "\n\n## Origin\n\n" + "word " * 20 + "[^b-1]\n\n## See also\n\n- [[a|A]]: x.\n\n"
            "## References\n\n[^b-1]: [[b|B (1970)]], p. 1.\n")
    def has(text, tier, needle=""):
        got = audit_text("x", text, set())
        assert got[0] == tier and needle in "; ".join(got[1]), (needle, got)
    has(good, "pass")
    has(good.replace("## See also", "## Connections"), "fail-hard", "old sections: Connections")
    has(good.replace("## Origin", "## References\n\nx\n\n## Origin"), "fail-hard", "must close the page")
    has(good.replace("[^b-1]:", "[^b-2]:"), "fail-hard", "without a note: b-1")
    has(good.replace("**Hyperreality** is", "Baudrillard's theory of"), "fail-soft", "not a definition")
    has(good.replace("## Origin\n\n", "## Origin\n\nThe vault's anchor. "), "fail-soft", "talks about the vault 1x")
    has(good.replace("## Origin\n\n", "## Origin\n\n" + "- a\n" * 9 + "\n"), "fail-soft", "9 bullets in a row")
    has(good.replace("## Origin\n\n", "## Origin\n\n- "), "fail-soft", "no paragraphs")
    has(good.replace("## Origin\n\n", "## Origin\n\n*Title* "), "pass")
    has(good.replace("## Origin\n\n", "## Origin\n\n" + "[[a]] " * 3), "fail-soft", "linked too often: a")
    has(good.replace("## Origin\n\n", "## Origin\n\n[[a|*A*]] "), "fail-soft", "1 links with asterisks")
    has(good.replace("type: concept", "type: source"), "fail-hard", "missing sections: Summary")
    has(good.replace("type: concept", "type: concept\nlang: es"), "fail-soft", "text is in English")
    print("self-test passed")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", help="vault subdir to audit (default: all content dirs)")
    ap.add_argument("--page", help="stem of one page: print what it is missing")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()

    dirs = [args.dir.strip("/")] if args.dir else ["concepts", "entities", "sources", "topics", "projects"]
    all_stems = {f.stem for d in ("concepts", "entities", "sources", "topics", "projects", "notes", "queries")
                 for f in (VAULT / d).rglob("*.md") if (VAULT / d).is_dir()}

    if args.page:
        found = [f for d in dirs for f in (VAULT / d).rglob(f"{args.page}.md")]
        if not found:
            sys.exit(f"no page called {args.page}")
        tier, issues = audit(found[0], all_stems)
        print(tier, *issues, sep="\n- ")
        sys.exit(tier == "fail-hard")

    tiers = {"fail-hard": [], "fail-soft": [], "stub": [], "pass": []}
    for d in dirs:
        for f in sorted((VAULT / d).rglob("*.md")):
            tier, issues = audit(f, all_stems)
            tiers[tier].append((f.relative_to(VAULT).as_posix(), issues))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Quality Worklist\n\nScope: {', '.join(dirs)}. "
             f"hard={len(tiers['fail-hard'])} soft={len(tiers['fail-soft'])} "
             f"stub={len(tiers['stub'])} pass={len(tiers['pass'])}\n"]
    for tier in ("fail-hard", "fail-soft", "stub"):
        lines.append(f"\n## {tier}\n")
        for rel, issues in tiers[tier]:
            lines.append(f"- `{rel}` — {'; '.join(issues) or '(declared stub)'}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    print(f"fail-hard={len(tiers['fail-hard'])} fail-soft={len(tiers['fail-soft'])} "
          f"stub={len(tiers['stub'])} pass={len(tiers['pass'])} -> {OUT}")
    sys.exit(1 if tiers["fail-hard"] else 0)


if __name__ == "__main__":
    main()
