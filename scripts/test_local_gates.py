"""Self-check for the local pipeline's gates. No model, no network, no vault writes.

    python scripts/test_local_gates.py

Every assertion here corresponds to a failure actually observed while measuring a
local model against Claude-written pages - see MD/LOCAL-PIPELINE.md.
"""
import contextlib, pathlib, sqlite3, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "workers"))
import local_night_worker as W          # noqa: E402

SRC = "Real sentence about zoe and bios in the posthuman debate that we can quote exactly."
checks = []


@contextlib.contextmanager
def small_vault():
    """A throwaway vault, so these checks do not depend on which pages exist."""
    old = W.AKIRA, W.RAG_DB
    with tempfile.TemporaryDirectory() as td:
        W.AKIRA = pathlib.Path(td)
        W.RAG_DB = W.AKIRA / "akira.sqlite"
        (W.AKIRA / "akira" / "topics").mkdir(parents=True)
        try:
            yield W.AKIRA / "akira"
        finally:
            W.AKIRA, W.RAG_DB = old


def check(name):
    def deco(fn):
        checks.append((name, fn))
        return fn
    return deco


@check("chunk_text: overlap intact, nothing lost")
def _():
    t = "".join(chr(97 + i % 26) for i in range(20000))
    c = W.chunk_text(t)
    assert c[0][-W.CHUNK_OVERLAP:] == c[1][:W.CHUNK_OVERLAP]
    assert t[:W.CHUNK_CHARS] == c[0] and t.endswith(c[-1])


@check("section_headings: finds real headings, drops running heads")
def _():
    doc = ("VOLUMEN 16 - NUMERO 35\nIntro line.\n1. Importancia de la educacion vial\n"
           "body text here\nVOLUMEN 16 - NUMERO 35\n"
           "2. Educacion vial: un breve analisis comparativo internacional\n"
           "croacia 70-100 horas en escuela de manejo\nVOLUMEN 16 - NUMERO 35\n"
           "3. El caso de Mexico\naguascalientes 375 a 860\n")
    got = [h for _, h in W.section_headings(doc)]
    assert got == ["1. Importancia de la educacion vial",
                   "2. Educacion vial: un breve analisis comparativo internacional",
                   "3. El caso de Mexico"], got
    # a running head repeated on every page is furniture, never a heading
    assert not any("VOLUMEN" in h for h in got)
    assert [h for _, h in W.section_headings("Methods\nWe did things.\nResults\nWe found things.\n")] \
        == ["Methods", "Results"]
    # table cells starting with a bare number are not headings - measured, these
    # matched and '23 minutes of MVPA gained per day' displaced 'Discussion' as
    # a real chunk's label
    cells = ("Discussion\n30 horas de practica, examen ocular\n2 dias\n"
             "23 minutes of MVPA gained per day\n3.1. Accidentes de transito\n")
    assert [h for _, h in W.section_headings(cells)] == ["Discussion", "3.1. Accidentes de transito"]


@check("labeled_chunks: every chunk carries the section it falls under")
def _():
    # the real failure: Croatia's hours live under the international-comparison
    # heading, Mexican state fees under 'El caso de Mexico'. A chunk starting
    # mid-section must still know which one it is in.
    doc = ("1. Importancia\n" + "a" * 9000 +
           "\n2. Analisis comparativo internacional\n" + "croacia 70-100 horas\n" + "b" * 9000 +
           "\n3. El caso de Mexico\n" + "aguascalientes 375\n" + "c" * 9000)
    pairs = W.labeled_chunks(doc)
    assert len(pairs) == len(W.chunk_text(doc)), "chunking changed"
    assert "".join(c for _, c in pairs[:1]) == W.chunk_text(doc)[0], "text altered"
    secs = [s for s, _ in pairs]
    assert secs[0].startswith("1."), secs
    assert any(s.startswith("2.") for s in secs), secs
    assert any(s.startswith("3.") for s in secs), secs
    # a chunk that begins in the middle of section 3 is still labelled section 3
    assert secs[-1].startswith("3."), secs
    # no headings at all -> empty labels, never a crash
    assert all(s == "" for s, _ in W.labeled_chunks("x" * 20000))


@check("digest_prompt: carries section + subject rule + the source-type hint")
def _():
    p = W.digest_prompt("some text", 2, 7, "pdf", "3. El caso de Mexico")
    assert "3. El caso de Mexico" in p
    assert "NAME THE SUBJECT" in p
    assert W.SOURCE_HINTS["pdf"] in p, "SOURCE_HINTS still not reaching the model"
    assert W.SOURCE_HINTS["pptx"] in W.digest_prompt("t", 1, 1, "pptx")
    assert "It falls under the heading" not in W.digest_prompt("t", 1, 1, "pdf")


@check("strip_references: cuts bibliography, ignores body mentions")
def _():
    body = "Intro text. " * 400
    assert "Someone" not in W.strip_references(body + "\nReferences\n[1] Someone. 2020.\n")
    # two-column PDFs leave the heading trailing on another line
    assert "Someone" not in W.strip_references(body + "\nons      References\n[1] Someone. 2020.\n")
    early = "References are discussed here.\n" + body
    assert W.strip_references(early) == early


@check("_filter_digest: drops fabricated quotes, echo and placeholders")
def _():
    chunk = "Recess design added seven minutes of MVPA per day in the pooled analysis."
    got = W._filter_digest(
        '- recess adds 7 min\n- 2-5 bullets:\nQUOTE: None\n'
        'QUOTE: "Recess design added seven minutes of MVPA per day"\n'
        'QUOTE: "Walking groups were the single most promising adult policy"\n', chunk)
    assert "2-5 bullets" not in got and "None" not in got
    assert "Recess design added seven minutes" in got
    assert "Walking groups" not in got


@check("unverified_quotes: splice caught, real quote passes")
def _():
    assert W.unverified_quotes('## Quotations\n\n- "%s: and an invented tail here"\n'
                               % SRC[:40], SRC)
    assert W.unverified_quotes('> "%s"' % SRC, SRC) == []
    assert W.unverified_quotes('> "Real sentence about zoe ... we can quote exactly."', SRC) == []
    # trailing page ref and attribution lines are not quotations
    assert W.unverified_quotes('> "%s" (p. 4)\n> - Someone, 2023' % SRC, SRC) == []
    # inline quoted terms in prose are not quotations
    assert W.unverified_quotes('## Summary\n\n- The term "zoe" matters here.\n', SRC) == []


@check("drop_unverified_quotes: adjacent quotes judged separately")
def _():
    t = ('# T\n\n## Quotations\n\n> "%s"\n> "A completely invented sentence not in source"\n'
         % SRC)
    out, dropped = W.drop_unverified_quotes(t, SRC)
    assert dropped == 1
    assert "Real sentence about zoe" in out
    assert "completely invented" not in out
    assert W.unverified_quotes(out, SRC) == []


@check("demote_broken_links: real kept, invented unwrapped")
def _():
    stems = {"posthumanism", "posthuman-subjectivity"}
    out = W.demote_broken_links(
        "See [[posthumanism]], [[Agamben 2005:43]], [[1]], [[posthuman-subjectivity|it]].", stems)
    assert "[[posthumanism]]" in out and "[[posthuman-subjectivity|it]]" in out
    assert "[[Agamben" not in out and "[[1]]" not in out
    assert "Agamben 2005:43" in out
    assert W.broken_links(out, stems) == []


@check("normalize_quote_style: bullets to blockquotes, idempotent")
def _():
    t = '# T\n\n## Summary\n\n- a\n\n## Quotations\n\n- "%s"\n\n## See also\n\n- [[x]]\n' % SRC
    o = W.normalize_quote_style(t)
    assert '> "%s"' % SRC in o
    assert "\n- a\n" in o and "- [[x]]" in o
    assert W.normalize_quote_style(o) == o


@check("restore_frontmatter: rebuilds, merges, never duplicates")
def _():
    draft = ("---\ntitle: T\ntype: source\nsource-type: article\nstatus: draft\n"
             "topics: [posthumanism]\n---\n\n# T\n")
    bare = W.restore_frontmatter("# T\n\n## Summary\n\n- a 1\n", draft)
    assert bare.startswith("---") and "source-type: article" in bare
    assert "status: draft" not in bare and bare.count("---") == 2
    part = W.restore_frontmatter("---\ntitle: T\n---\n\n# T\n", draft)
    assert "topics: [posthumanism]" in part and "status: draft" not in part
    full = draft.replace("status: draft\n", "") + "\n## Summary\n\n- a 1\n"
    assert W.restore_frontmatter(full, draft).count("title: T") == 1


@check("unverified_figures: judges prose, not wikilink page names")
def _():
    src = "The study reports 42 cases in the sample."
    ki = ("## Summary\n\n- Context in "
          "[[barcenas-2015-movilidad-envejecimiento-monterrey]] with 42 cases.\n")
    # '2015' lives only inside a page name - it rejected a whole page once
    assert W.unverified_figures(ki, src) == []
    assert W.unverified_figures("## Summary\n\n- It rose to 9999 units.\n", src) == ["9999"]


@check("split_link_runs: malformed '[[a],[b]]' handed to the link gates")
def _():
    t = "See [[deery-1999],[blows-et-al-2005]] for detail."
    o = W.split_link_runs(t)
    assert o == "See [[deery-1999]] [[blows-et-al-2005]] for detail.", o
    # invisible to broken_links() before, caught after
    assert W.broken_links(t, {"real"}) == []
    assert W.broken_links(o, {"real"}) == ["blows-et-al-2005", "deery-1999"]
    assert W.split_link_runs("[[a]] and [[b]]") == "[[a]] and [[b]]"


@check("drop_duplicate_frontmatter: second block (fabricated ids) removed")
def _():
    t = ('---\ntitle: "T"\nzotero-uri: zotero://select/items/@realKey\n---\n'
         '---\ntitle: "T"\nzotero-uri: zotero://select/items/@fabricated-key\n---\n'
         '\n# T\n\nBody.\n')
    o = W.drop_duplicate_frontmatter(t)
    assert "@fabricated-key" not in o, o
    assert "@realKey" in o and o.count("---") == 2
    assert "# T" in o and "Body." in o
    assert W.drop_duplicate_frontmatter(o) == o, "not idempotent"
    # a horizontal rule far down the body is not a frontmatter block
    normal = '---\na: 1\n---\n\n# T\n\ntext\n\n---\n\nmore text\n'
    assert W.drop_duplicate_frontmatter(normal) == normal


@check("unsupported_claims: catches the real LGMSV/Croatia misattribution")
def _():
    # The exact failure from MD/LOCAL-PIPELINE.md section 7, with the two
    # sections of santos-2024-educacion-vial-mexico that produced it.
    src = ("2. Educacion vial: un breve analisis comparativo internacional\n"
           "Japon campamento de manejo obligatorio. Croacia 70-100 horas en "
           "escuela de manejo, examen teorico y practico. Australia 120 horas "
           "de experiencia practica.\n"
           "3. El caso de Mexico\n"
           "La Ley General de Movilidad y Seguridad Vial LGMSV de 2022 establece "
           "un marco nacional; los estados conservan facultades para emitir "
           "licencias, con costos de 375 a 860 pesos.\n")
    # a linearised table: label and value land in separate blocks
    src += ("Chihuahua reporto la tasa mas alta con 18.77 accidentes por cada "
            "1,000 habitantes.\nEsto significa que aproximadamente 19 personas "
            "estuvieron involucradas en un accidente.\n")

    def flags(bullet):
        return [f for f, _ in W.unsupported_claims("## Summary\n- " + bullet + "\n", src)]

    # correct attributions pass, including a figure that only exists as a table
    # cell whose label is a separate block
    assert flags("Croacia exige 70-100 horas en escuela de manejo y Australia 120 horas.") == []
    assert flags("Chihuahua reporto la tasa mas alta con 18.77 accidentes.") == []

    # the sentence that actually shipped: Croatia's figure attributed to the law
    assert flags("El 2022 LGMSV exige entre 70 y 100 horas de formacion.") == ["70-100"]
    # 'entre 70 y 100' is the same figure as '70-100' - the rephrasing evaded an
    # earlier version of this gate and shipped the misattribution a third time
    assert flags("La LGMSV exige 70-100 horas en Mexico.") == ["70-100"]
    # and a figure lifted onto a neighbouring state
    assert "18.77" in flags("Nuevo Leon alcanzo 18.77 accidentes por cada 1,000 habitantes.")

    # nothing to cross-check, and absent figures are unverified_figures()' job
    assert flags("Prose carrying no figures at all.") == []
    assert flags("Some claim about 999999 unrelated units.") == []

    # --- false positives measured in a live run; each rejected a correct page ---
    # 1. the page's language differs from the source's ('Croatia' / 'Croacia')
    assert flags("Croatia requires 70-100 hours, while Australia mandates 120 hours.") == []
    # 2. '(p. 67)' is a citation, not a claim about anything
    assert flags("Mexico shows gaps in Chihuahua enforcement (p. 67).") == []
    # 3. one clean occurrence vindicates a figure: 18.77 also appears in a
    #    sentence naming nobody, so requiring only *some* rival over-rejects
    src2 = src + "\nUp to 18.77 units were recorded in the short term.\n"
    assert [f for f, _ in W.unsupported_claims(
        "## Summary\n- Nuevo Leon alcanzo 18.77 accidentes.\n", src2)] == []


@check("verify_claims: catches a reversed claim, tolerates a broken call")
def _():
    # the polarity inversion that shipped: source says these states report the
    # LOWEST rates, the page said 'higher ... warranting intervention'. Every
    # figure is genuinely present, so only entailment can see it.
    sections = {"S5": ("Los estados de Zacatecas, Tlaxcala, Tabasco, Chiapas y "
                       "Oaxaca se distinguen por reportar las tasas mas bajas de "
                       "accidentes. Zacatecas 0.24, Chiapas 0.55, Oaxaca 0.42.")}
    page = ("## Summary\n\n- Chiapas (0.55) and Oaxaca (0.42) report higher "
            "rates than Zacatecas (0.24), warranting targeted intervention.\n")
    # mechanical gate is blind to it - that is the whole point
    assert W.unsupported_claims(page, sections["S5"]) == []
    assert W.best_section(W._claim_text(page.split("\n\n")[1]),
                          {t: W._norm_for_match(c) for t, c in sections.items()}) == "S5"
    got = W.verify_claims(page, sections, ask_fn=lambda p, system=None: "UNSUPPORTED\nEVIDENCE: tasas mas bajas")
    assert len(got) == 1 and got[0][0] == "S5", got
    assert W.verify_claims(page, sections, ask_fn=lambda p, system=None: "SUPPORTED\nEVIDENCE: x") == []

    # a failing model call must never reject a page
    def boom(p, system=None):
        raise RuntimeError("LM Studio down")
    assert W.verify_claims(page, sections, ask_fn=boom) == []
    # inert without a digest
    assert W.verify_claims(page, None, ask_fn=boom) == []


@check("looks_valid: rejects the shapes that shipped before")
def _():
    good = ('---\nt: 1\n---\n\n# T\n\npara\n\n## Summary\n\n- a 1\n- b 2\n- c 3\n- d 4\n- e 5\n\n'
            '## See also\n\n- [[x]] and [[y]]\n')
    assert W.looks_valid(good)
    assert not W.looks_valid(good.replace("# T\n\npara\n\n", ""))          # no H1
    assert not W.looks_valid(good.replace(" and [[y]]", ""))               # <2 links
    assert not W.looks_valid(good.replace("- e 5\n", ""))                  # <5 ideas
    assert not W.looks_valid(good + "\n## Quotations\n\n- not a blockquote here\n")
    padded = good.replace("- e 5\n", "".join(f"- pad {i}\n" for i in range(13)))
    assert not W.looks_valid(padded), "17 key ideas is padding, spec says 3-8"


@check("finalize_page: full path repairs then judges")
def _():
    draft = ("---\ntitle: T\ntype: source\nsource-type: article\nstatus: draft\n"
             "topics: [posthumanism]\n---\n\n# T\n")
    raw = ('# T\n\nSummary paragraph.\n\n## Summary\n\n- a 1\n- b 2\n- c 3\n- d 4\n- e 5\n\n'
           '## Quotations\n\n- "%s"\n- "An invented sentence absent from the source text"\n\n'
           '## See also\n\n- [[posthumanism]], [[posthuman-subjectivity]], [[nope-not-real]]\n'
           % SRC)
    with small_vault() as vault:
        for stem in ("posthumanism", "posthuman-subjectivity"):
            (vault / "topics" / f"{stem}.md").write_text("# x\n", encoding="utf8")
        out, rep = W.finalize_page(raw, draft, SRC)
        kept = W.finalize_page(draft.replace("draft", "stub") + raw[4:], draft, SRC)[0]
    assert rep["dropped"] == 1 and rep["demoted"] == 1
    assert rep["bad_quotes"] == 0 and rep["dead"] == [] and rep["accept"]
    assert "status:" not in kept and "status:" not in out    # a filled page is no longer a stub
    assert "source-type: article" in out          # frontmatter rebuilt
    assert '> "Real sentence' in out              # normalized + kept
    assert "An invented sentence" not in out      # pruned
    assert "nope-not-real" in out and "[[nope-not-real]]" not in out


@check("finalize_page: one valid link fails the spec bar of >=2")
def _():
    draft = "---\ntitle: T\ntype: source\nstatus: stub\n---\n\n# T\n"
    raw = ('# T\n\nSummary.\n\n## Summary\n\n- a 1\n- b 2\n- c 3\n- d 4\n- e 5\n\n'
           '## See also\n\n- [[posthumanism]] only\n')
    with small_vault() as vault:
        (vault / "topics" / "posthumanism.md").write_text("# x\n", encoding="utf8")
        _, rep = W.finalize_page(raw, draft, SRC)
    assert rep["dead"] == []
    assert not rep["accept"] and not rep["shape_ok"]


@check("close_frontmatter: closes an unterminated block")
def _():
    t = ('---\ntitle: "T"\ntype: source\ntopics: [x]\n\nBody prose starts here.\n\n'
         '## Summary\n\n- a 1\n')
    o = W.close_frontmatter(t)
    assert len(o.split("---")) == 3, "did not close"
    assert 'title: "T"' in o.split("---")[1]
    assert "Body prose starts here." in o.split("---")[2]
    assert W.close_frontmatter(o) == o, "not idempotent"
    valid = "---\na: 1\n---\n\nbody\n"
    assert W.close_frontmatter(valid) == valid
    assert W.close_frontmatter("# No frontmatter\n") == "# No frontmatter\n"


@check("ensure_h1: inserts from frontmatter, idempotent")
def _():
    t = '---\ntitle: "My Title"\ntype: source\n---\n\nSummary.\n\n## Summary\n\n- a\n'
    o = W.ensure_h1(t)
    assert "# My Title" in o and o.count("---") == 2
    assert W.ensure_h1(o) == o, "not idempotent"
    assert W.ensure_h1("---\nx: 1\n---\n\n# Already\n").count("# Already") == 1


@check("ensure_topic_link: only verified edges, skips well-linked pages")
def _():
    pt = "---\ntitle: T\ntopics: [posthumanism]\n---\n"
    weak = "# T\n\n## See also\n\n- [[posthuman-subjectivity]] alone.\n"
    strong = "# T\n\n## See also\n\n- [[a]] and [[b]].\n"
    with small_vault() as vault:
        (vault / "topics" / "posthumanism.md").write_text(
            "## Sources\n\n- [[braidotti-2013-the-posthuman|Braidotti (2013)]]: x.\n", encoding="utf8")
        assert "[[posthumanism]]" in W.ensure_topic_link(weak, pt, "braidotti-2013-the-posthuman")
        assert "[[posthumanism]]" not in W.ensure_topic_link(weak, pt, "not-listed-xyz")
        assert W.ensure_topic_link(strong, pt, "braidotti-2013-the-posthuman") == strong


@check("rag_candidates: demands relevance signal, no blanket type bonus")
def _():
    # a welding report must not be offered unrelated concept pages just because
    # they are concepts - that produced [[biopolitics]] links that resolved
    pt = "---\ntitle: Arc welding report\ntags: [manufacturing]\n---\n"
    with small_vault():
        con = sqlite3.connect(W.RAG_DB)
        con.execute("create table pages(stem, title, tags, type)")
        con.executemany("insert into pages values(?,?,?,?)", [
            ("biopolitics", "Biopolitics", "theory", "concept"),
            ("agile-scrum", "Agile Scrum", "project-management", "concept"),
            ("arc-welding", "Shielded electrode welding", "manufacturing", "concept"),
            ("welding-report", "Arc welding report", "manufacturing", "source")])
        con.commit()
        con.close()
        got = W.rag_candidates(pt, "The electrode was held at 90 amperes.", stem="welding-report")
    assert got == ["arc-welding"], got


if __name__ == "__main__":
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"  ok   {name}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {name}  {e}")
    print(f"\n{len(checks) - failed}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
