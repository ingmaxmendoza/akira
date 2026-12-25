"""Turn inline citations into numbered notes and check them against the originals.

    python scripts/cite.py hyperreality [more stems]     # rewrites those pages, prints what to fix
    python scripts/cite.py --self-test

Write a claim followed by [@source-stem|p. 12] (or [@source-stem] for a web page, or
[@source-stem|p. 12|Someone, introduction to]). This replaces each one with a [^label] note,
adds the note under ## References, and warns when a page is not in the original or when a quotation
is not on the cited page. Ends with the style audit of the page. Format: MD/STYLE-GUIDE.md section 5.
"""
import functools
import re
import sys
import unicodedata

import audit_page_quality as A
import rag_utils as U

CITE_RE = re.compile(r"\[@([^\]|\s]+)(?:\|([^\]|]*))?(?:\|([^\]|]*))?\]")
DEF_RE = re.compile(r"^\[\^([^\]]+)\]: (.*)$", re.M)
QUOTE_RE = re.compile(r'"([^"\n]{12,})"|“([^”\n]{12,})”')


ACRONYMS = {
    "Museo de Arte Contemporáneo de Monterrey": "MARCO",
    "Instituto Nacional de Estadística y Geografía": "INEGI",
    "International Organization for Standardization": "ISO",
    "Occupational Safety and Health Administration": "OSHA",
    "Organización Mundial de la Salud": "WHO",
    "Wikipedia, la enciclopedia libre": "Wikipedia",
    "Secretaría de Educación Pública": "SEP",
}


def squash(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", text)


def short_name(apa7, title):
    """'Ulrich, K. T., & Eppinger, S. D. (2016). ...' -> 'Ulrich & Eppinger (2016)'"""
    head = re.split(r"\s*\(", apa7 or "", maxsplit=1)[0].strip().rstrip(".")
    year = re.search(r"\((\d{4}|s\.\s?f\.|n\.\s?d\.)", apa7 or "")
    people = re.findall(r"([^,&]+), (?:[^\W\d_]\.[- ]?)+", head + ".")
    people = [p.strip() for p in people]
    who = people[0] if len(people) == 1 else " & ".join(people) if len(people) == 2 else f"{people[0]} et al." if people else head
    who = next((v for k, v in ACRONYMS.items() if who.startswith(k)), who) or title
    who = re.split(r" \[|;|, (?=\D)", who)[0] if len(who) > 40 else who
    when = year.group(1).replace(" ", "") if year else ""
    when = "n.d." if when in ("s.f.", "n.d.", "") else when
    return f"{who} ({when})"


@functools.lru_cache(None)
def source(stem):
    """(name shown in the note, full original text or None, PDF page minus printed page)"""
    path = U.resolve_vault_path(U.load_config()) / "sources" / f"{stem}.md"
    if not path.exists():
        return None, None, 0
    meta, _ = U.parse_frontmatter(path.read_text(encoding="utf-8"))
    row = U.open_db(U.load_config()).execute("SELECT text FROM originals WHERE stem=?", (stem,)).fetchone()
    return short_name(str(meta.get("apa7") or ""), str(meta.get("title") or stem)), row[0] if row else None, meta.get("page-offset") or 0


def printed(pdf, offset):
    """PDF page -> printed page. offset is a number, or "-9, 12:-10" (from PDF page 12 on, -10) when a scan lacks pages."""
    now = 0
    for part in str(offset).split(","):
        start, _, value = part.rpartition(":")
        now = int(value) if pdf >= int(start or 0) else now
    return pdf - now


def passage(text, place, offset=0):
    """The cited (printed) pages of an original, or None when it has no such page."""
    marks = list(re.finditer(r"^\[(?:p\.|slide) (\d+)\]", text, re.M))
    nums = [int(n) for n in re.findall(r"\d+", place or "")]
    if not marks or not nums or not re.match(r"(?:pp?\.|slides?)\s", place):
        return text
    first, last = nums[0], nums[-1] if re.search(r"\d\s*[-–,]\s*\d", place) else nums[0]
    out = [text[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)]
           for i, m in enumerate(marks) if first <= printed(int(m.group(1)), offset) <= last]
    return "\n".join(out) if out else None


def convert(raw, lookup=source):
    """(new page text, problems)"""
    head, _, old_refs = raw.partition("\n## References")
    notes, by_key, problems = dict(DEF_RE.findall(old_refs)), {}, []

    for line in head.splitlines():
        quotes = [(m.end(), m.group(1) or m.group(2)) for m in QUOTE_RE.finditer(line)]
        for end, quote in quotes:
            cite = CITE_RE.search(line, end)
            _, text, offset = lookup(cite.group(1)) if cite else (None, None, 0)
            if not text:
                continue
            parts = [squash(p) for p in re.split(r"\[?(?:\.\.\.|…)\]?", quote) if squash(p)]
            if any(p not in squash(passage(text, cite.group(2), offset) or "") for p in parts):
                where = "is elsewhere in it" if all(p in squash(text) for p in parts) else "is NOT in the original"
                problems.append(f'quote "{quote[:60]}" {where} ({cite.group(1)}, {cite.group(2)})')

    def note(m):
        stem, place, before = m.group(1), (m.group(2) or "").strip(), (m.group(3) or "").strip()
        name, text, offset = lookup(stem)
        if name is None:
            problems.append(f"no source page {stem}")
            return m.group(0)
        if text and passage(text, place, offset) is None:
            problems.append(f"{stem} has no {place}")
        body = f"{before + ' ' if before else ''}[[{stem}|{name}]]{', ' + place if place else ''}."
        if body not in by_key:
            same = next((k for k, v in notes.items() if v == body), None)
            num = re.search(r"\d+", place)
            base = label = re.sub(r"[^a-z0-9]", "", squash(name.split(" (")[0].split(" ")[0])) + (f"-{num[0]}" if num else "")
            n = 2
            while same is None and label in notes:
                label, n = f"{base}-{n}" if not num else f"{base}{'abcdefghij'[n - 1]}", n + 1
            by_key[body] = same or label
            notes[by_key[body]] = body
        return f"[^{by_key[body]}]"

    head = CITE_RE.sub(note, head)
    order = list(dict.fromkeys(A.NOTE_RE.findall(head)))
    refs = "\n".join(f"[^{k}]: {notes[k]}" for k in order if k in notes)
    return head.rstrip() + ("\n\n## References\n\n" + refs if refs else "") + "\n", problems


def self_test():
    assert short_name("Ulrich, K. T., & Eppinger, S. D. (2016). X", "s") == "Ulrich & Eppinger (2016)"
    assert short_name("Wikipedia. (2026, May 15). X", "s") == "Wikipedia (2026)"
    assert short_name("Bland, D. J., Ode, B., & Smith, A. (n.d.). X", "s") == "Bland et al. (n.d.)"
    assert short_name("García López, C. T. (2026). X", "s") == "García López (2026)"
    book = ("Han (2012)", "[p. 1]\nNada que ver\n[p. 2]\nel sujeto de rendi-\nmiento se explota\n", 0)
    out, bad = convert('# T\n\nHe says "sujeto de rendimiento" here.[@han|p. 2] Again.[@han|p. 2] New.[@han|p. 1]\n', lambda s: book)
    assert out == ('# T\n\nHe says "sujeto de rendimiento" here.[^han-2] Again.[^han-2] New.[^han-1]\n\n## References\n\n'
                   "[^han-2]: [[han|Han (2012)]], p. 2.\n[^han-1]: [[han|Han (2012)]], p. 1.\n") and not bad, (out, bad)
    assert convert(out, lambda s: book)[0] == out                       # running it twice changes nothing
    assert "elsewhere" in convert('"sujeto de rendimiento"[@han|p. 1]', lambda s: book)[1][0]
    assert "NOT in" in convert('"palabras inventadas aquí"[@han|p. 2]', lambda s: book)[1][0]
    assert "has no p. 9" in convert("x[@han|p. 9]", lambda s: book)[1][0]
    assert not convert('"sujeto de rendimiento"[@han|p. 101]', lambda s: (*book[:2], -99))[1]      # printed 101 = PDF 2
    assert [printed(n, "-9, 12:-10") for n in (11, 12)] == [20, 22] and printed(5, 2) == 3
    print("self-test passed")


def main():
    if "--self-test" in sys.argv:
        return self_test()
    vault = U.resolve_vault_path(U.load_config())
    stems = {f.stem: f for d in ("concepts", "entities", "sources", "topics", "projects", "notes", "queries")
             for f in (vault / d).rglob("*.md")}
    for stem in sys.argv[1:]:
        path = stems[stem]
        raw = path.read_text(encoding="utf-8")
        new, problems = convert(raw)
        if new != raw:
            path.write_text(new, encoding="utf-8", newline="\n")
        problems += [f"dead link [[{s}]]" for s in U.extract_wikilinks(new) if s not in stems]
        problems += [i for i in A.audit(path, set(stems))[1] if i not in problems]
        print(f"{stem}: ok" if not problems else f"{stem}:\n  - " + "\n  - ".join(problems))


if __name__ == "__main__":
    main()
