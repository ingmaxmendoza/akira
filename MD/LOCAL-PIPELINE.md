# The Local Fill Pipeline (`workers/local_night_worker.py`)

**How the local LM Studio model fills source pages, what it is allowed to write,
and what it is deliberately not trusted to do.** Written 2026-07-22 after
measuring a 24B local model against Claude-written reference pages.

The rule this file exists to enforce: **a wrong page costs more to find and undo
than a missing page costs to write later.** Every gate below prefers writing
nothing over writing something plausible and false.

---

## 1. Model setup

LM Studio must be running on `http://127.0.0.1:1234` with one chat model loaded.
`pick_model()` prefers whatever is *loaded* (via `/api/v0/models`), falling back
to list order — it no longer silently grabs the first model in the list.

Measured on an RTX 4060 Laptop (8 GB VRAM) + 32 GB RAM:

| | |
|---|---|
| Runtime | **CUDA 12** — not Vulkan. Vulkan could not load a 24B MoE at all (`ErrorOutOfDeviceMemory`); CUDA loads it in 23 s |
| Model | `liquid/lfm2-24b-a2b`, Q4_K_M, 13.43 GiB |
| Context | 32768, loaded with **`--parallel 1`**. By default llama-server runs `n_slots = 4` sharing one KV pool — concurrent requests exceed it (a 38k-token request plus a 28k one blew a 65536 pool), and round-robin across slots makes output non-reproducible. One slot also gives the whole context to each request |
| GPU offload | **0.30**. Not higher: 0.45 pushed VRAM to 6815 MiB, spilled into shared memory, and made a 12k-token page exceed 900 s |
| `TEMPERATURE` | **0.2**. 0.0 is fully reproducible (with `--parallel 1`) but terser — the same paper yielded 4 concrete specifics at 0.0 and 90 at 0.2. Richness wins; `trim_key_ideas()` absorbs the padding. Use 0.0 when you need identical reruns |

More GPU offload is not monotonically better. Past the point where KV cache and
compute buffers stop fitting, Windows falls back to shared memory and throughput
collapses.

`ask()` has **no timeout**. A slow local model on partial offload legitimately
takes many minutes on a large prompt.

## 2. Why the source text is chunked

Handing the model a whole document produced two measured failures:

- **Truncation.** `MAX_SOURCE_CHARS = 45000` silently discarded 29,000 characters
  (40%) of a 74k-char paper before the model saw it.
- **Fabrication.** Given a 12k-token PDF in one prompt, the model invented **5 of
  6 quotations** across two academic sources — fluent, plausible, and absent from
  the text. On a short HTML source in the same session it fabricated none.

So `digest_source()` map-reduces instead:

1. `strip_references()` cuts the bibliography (a heading in the last 60% of the
   document). Measured: 74,231 → 46,823 chars, **10 chunks → 7**. Four chunks of
   one paper were reference lists that the model "extracted" as findings and
   garbled in the process.
2. `chunk_text()` splits into 8000-char windows with 400-char overlap, so a claim
   spanning a boundary survives intact.
3. `labeled_chunks()` stamps each window with the section heading it falls under,
   so a chunk starting mid-section still knows its subject — see
   *Attribution units* below.
4. Each chunk is digested under `DIGEST_SYS` (*"You extract, you do not
   summarize"*) into bullets plus `QUOTE:` lines.
5. `_filter_digest()` checks every `QUOTE:` line against **its own chunk** and
   drops it if it is not verbatim. It also strips the model's echo of the
   instruction (`2-5 bullets:`) and `None` / `Not applicable` placeholders.

The page-writing call then sees a compact digest (≈4–9k chars) instead of the raw
document. Every prompt in the pipeline stays small, which is the regime where a
local model actually performs.

### Attribution units

Fixing extraction (§7, `-layout`) removed column fusion and left a second class
of error: on a document covering several subjects, the model attaches a fact to
the wrong one. Measured on `santos-2024-educacion-vial-mexico`, it reported
Croatia's and Australia's driver-training hours as requirements of Mexican
states, because the paper is about Mexico and compares other jurisdictions in one
section.

**No gate can catch this after the fact.** Every token is genuinely in the
document. A proximity gate was considered and measured against the real text:
`100 horas` sits **12 characters from `croacia` and 108 from `mexic`**, so any
co-occurrence window wide enough to be useful passes the wrong attribution. The
distinction only exists *before* the model reads the chunk.

So it is preserved there instead:

- `section_headings()` finds numbered headings (`3.1. Accidentes de tránsito`)
  and standard section words (`Methods`, `Conclusiones`), EN and ES. A line
  repeated 3+ times in the document is **page furniture, not a heading** — that
  one rule removes running heads like `VOLUMEN 16 · NÚMERO 35` and the author
  name, which sit atop every page and match any heading shape.
- A numbered heading **must** have the period (`2. `, not `30 `). Allowing a bare
  leading number matched table cells — `30 horas de práctica`, `2 días`, and
  `23 minutes of MVPA gained per day`, the last of which displaced `Discussion`
  as a real chunk's label. A missed heading costs nothing (the chunk keeps the
  previous real one); a false heading corrupts the very thing this protects.
- `labeled_chunks()` pairs each window with the last heading at or before its
  start, and `digest_source()` stamps the digest with `[from section: …]`. The
  stamp is written **in code, not asked of the model**, so it cannot be dropped.
- The digest prompt requires every bullet to name its subject ("Croatia requires
  70–100 hours", never "requirements are 70–100 hours") and to omit any figure
  the text does not attach to a subject. The page prompt forbids transferring a
  figure between subjects.

Verified against both measured documents: the Croatia/Australia rows land under
*"2. Educación vial: un breve análisis comparativo internacional"* and the
Mexican state fee table under *"3. El caso de México"*, and `alghannam` resolves
to exactly `ABSTRACT / Introduction / Methods / Results / Discussion /
Conclusion`.

This narrows the model's opportunity to conflate; it is **not a guarantee**, and
there is still no gate behind it. Hand-checking remains the only real check.

## 3. The gates

`finalize_page()` is the single code path between the model's answer and the
accept/reject decision. **The dry-run harness and the worker both call it** —
they drifted during development, and this is the fix.

Order matters: repair what is mechanically repairable, then judge what is left.

| Stage | What it does | Why |
|---|---|---|
| `close_frontmatter()` | Inserts the missing closing `---` | Measured: the model opened a frontmatter block and never closed it, so **Obsidian would swallow the whole body as frontmatter** — and every later repair silently bailed on the malformed shape. Runs first for that reason |
| `drop_duplicate_frontmatter()` | Deletes a second frontmatter block | Measured: a page came back with two `---` blocks, and the second carried a **fabricated `zotero-uri`** (`@santos-domingo-2024-edu-vial-perspectiva-9770826` for a real key of `@santos-dominguezEducacionVialPerspectiva`). It passed every gate — not a quote, not a figure, not a wikilink. `restore_frontmatter()` merges keys and never looked for a whole duplicate block |
| `split_link_runs()` | `[[a],[b]]` → `[[a]] [[b]]` | Measured: the model wrote `[[deery-1999],[blows-et-al-2005]]`, two invented citations. The `[[…]]` pattern cannot match that shape, so `broken_links()` never saw them and `demote_broken_links()` left them alone — **fabricated references shipped looking like links**. Normalising hands them to the gates that already exist |
| `restore_frontmatter()` | Re-adds dropped keys; rebuilds frontmatter entirely if the model emitted a bare body | It kept eating `source-type`, and one PDF came back with no frontmatter at all |
| `ensure_h1()` | Inserts `# <title>` from frontmatter when missing | The title is already known; regenerating a page over a missing heading is absurd |
| `ensure_topic_link()` | Adds the page's own topic to See also when under-linked — **only if the topic page actually lists this source** | Reference pages all carry this edge; the local model drops it, and <2 links fails the spec bar. Verified, so it is a fact rather than filler |
| `normalize_quote_style()` | `- "…"` → `> "…"` inside `## Quotations` | Model ignores the shape rule; punctuation is not worth a rejection |
| `drop_unverified_quotes()` | Deletes quote blocks absent from the source | Chunking cut fabrication but did not end it |
| `demote_broken_links()` | `[[Agamben 2005:43]]` → `Agamben 2005:43` | Keeps the claim, keeps the graph clean |
| `trim_key_ideas()` | Cuts a padded list to the 8 densest bullets | At 0.2 the model wrote 19 ideas carrying 69 specifics — richer than the reference but past the 3-8 spec. Asking it to self-trim failed; ranking by concrete detail keeps both the richness and the shape |
| `weak_key_ideas()` | Rejects when most Summary bullets carry neither a figure nor a named entity | The system prompt always said "a Summary bullet with no specific detail is a failed Summary bullet" — stated, never enforced, so a page with **0 specifics** passed every gate. With the retry feeding it back, one HTML page went 0 → 17 specifics and another 7 → 25 |
| `looks_valid()` | H1, 5-10 key ideas, ≥2 wikilinks, blockquote style, no `TODO` | The original check passed pages with 0 links and 0 specifics |
| `unsupported_claims()` | Rejects a figure whose own sentence in the source names none of the claim's subjects | The misattribution gate. Caught `70-100` credited to the LGMSV (it is Croatia's), `18.77` credited to Nuevo León (it is Chihuahua's) and `0.42` credited to Zacatecas (it is Tlaxcala's/Oaxaca's) — all three had shipped through every other gate, because every token is genuinely in the document |
| `unverified_figures()` | Rejects any number in Summary bullets absent from the source | The specificity push made Summary bullets carry figures, and figures were ungated. Caught a fabricated `100` in live output on its first run. Presence is not correct attribution — this catches invention, not misreading. **Wikilink targets are stripped before scanning**: a page name is not a claim, and `[[barcenas-2015-…]]` once rejected a whole page over the "figure" `2015` |
| `unverified_quotes()` | Belt and braces — nothing unverifiable is ever written | |
| `broken_links()` | Validated against every real vault stem | |

### Quote verification, precisely

`_quote_spans()` collects only what the page **presents as quotation**:
blockquotes anywhere, plus bullets inside `## Quotations`. It deliberately ignores
inline quoted terms in prose (`the term "zoe" means…`) and the `apa7:` field —
checking those rejects nearly every page.

Matching folds accents, hyphenation, and punctuation, because PDF extraction
sprinkles hyphens mid-word and a truncated quote turns a trailing comma into a
period. Every ellipsis-separated fragment must be present: the model **splices**
— a real heading welded to an invented sentence — so matching a leading window is
not enough.

One quote per `>` line. Only an attribution line (`> — Author, 2023`) attaches to
the quote above it, so a fabricated quote cannot take a genuine neighbour with it.

### Link candidates

The prompt carries an allow-list of real stems. The model cannot recall vault
stems; before this, **every** dry-run rejection was an invented wikilink —
`[[Agamben 2005:43]]`, `[[World Bank Practice Manager]]`, and a slide deck that
produced 28 links all named after slide numbers.

Two sources, merged and filtered against the real stem set:

- `candidate_stems()` — the page's own `topics:`, those topics' member sources,
  and existing concepts.
- `rag_candidates()` — scored from `rag_store/akira.sqlite` by tag overlap and
  distinctive title tokens appearing in the source text. **No model calls, no
  embeddings.** This is what rescues pages with `topics: []`: a welding report
  scored 60 irrelevant concept stems under the topic-only list and produced 1
  link; with RAG candidates it found the matching lab guide and
  `engineering-manufacturing`, and reached 4.

If the page is still under-linked, `ensure_topic_link()` adds its topic (only
when that topic page really lists this source), then `add_backlink()` adds a page
that already links **to** this source in the graph. Both are existing assertions,
not invented relevance.

A source with no topic, empty `related:`, and no inbound edges simply cannot
reach the 2-link bar — measured on a social media post — and is correctly rejected
rather than padded.

### Resolution is not correctness

`rag_candidates()` originally gave every topic and concept a blanket `+1`, so
pages with **zero** relevance signal still entered the allow-list. A welding lab
report was duly handed `biopolitics` and `agile-scrum`, and the model linked
both. They resolved. `broken_links()` returned clean. They were nonsense.

Scoring now demands a real signal (tag overlap or a distinctive title token found
in the source text, `score >= 2`); page type only breaks ties between candidates
that already scored. Guarded by a test.

This is the same failure as the concept-page experiment's `[[general-will]]`
link, and it is worth stating as a standing limit: **a gate can prove a link
resolves, never that it belongs.** Keep candidate lists relevance-scored, because
whatever reaches the allow-list will eventually appear on a page.

### HTML extraction

`extract_html()` uses BeautifulSoup: drops `<script>`/`<style>`/`<nav>`, inserts
real block boundaries, keeps `datetime` attributes and `img alt` text, with a
regex fallback if bs4 is missing. The old one-liner kept script bodies and
collapsed ~30 separate posts into one soup.

**It did not change the measured pages**, because `extract_text()` prefers
Zotero's `.zotero-ft-cache` over the attachment. Those pages were already reading
clean text with 148 digits available while the model used 7 — the gap was the
model under-using detail, not extraction starving it. The fix still matters for
sources with no Zotero cache; it was not the cause of the weakness.

### Per source type

`source_kind()` returns `pdf` / `html` / `pptx`, and `SOURCE_HINTS` tells the
digest what "specific" means for each: figures, sample sizes and page numbers for
papers; prices, dates, place and organisation names for web pages; slide claims
and `[slide N]` for decks. (This was **dead code until 2026-07-22** — `kind` was
passed through three functions and never used. See §8.) Papers also get `paginate()`, which tags pages with
their **printed** numbers (inferred from page furniture — a journal offprint
starts at p. 213, not p. 1), so quotes can be page-cited as the spec asks.

**Digest only above `DIGEST_MIN_CHARS` (= one chunk).** Lowering it to 2500 to
help short HTML made things worse: a 3359-char page compressed to a 465-char
digest and its specifics fell 9 → 0. The extraction pass exists to fix overload;
where there is no overload it just discards detail. Short sources go in raw.

## 4. Attachment types

`extract_text()` handles PDF (`pdftotext`, then pymupdf), HTML, and **PPTX**
(`python-pptx`, emitting `[slide N]` markers that give decks natural page
references). 14 deck sources previously skipped silently.

Image-only PDFs still return `None` and are left for Claude's visual reading.

## 5. What the local model is NOT used for

Measured against held-out Claude pages, with an allow-list of real stems supplied:

| Task | Result |
|---|---|
| **Concept page** | Duplicated `posthuman-subjectivity` — the exact page the prompt forbade duplicating. Wrong heading level, no H1, missing template fields |
| **Topic synthesis** | Fluent, named real authors, **0 wikilinks** against an explicit rule and a supplied allow-list |
| **Person entity** | **114 characters.** Frontmatter fields, no delimiters, no body |

The pattern: the model does **mechanical transformation with the answer in front
of it**, and fails at **judgment** — deciding what deserves a page, avoiding
duplication, holding a template across a long generation.

`BUILD-CONCEPTS`, `BUILD-TOPICS`, and the `BUILD-PEOPLE/ORGANIZATIONS/PLACES`
work orders stay Claude-only. The concept page it produced is the instructive
case: 10 of 11 links resolved, and it still wrote `[[general-will]] is replaced
by distributed agency`, which is a valid link and incoherent. **Link resolution
is not link correctness, and no gate catches that.**

## 6. Measured yield

Dry runs against real vault pages, held-out and refilled, scored by
`finalize_page()`. Each row is a different pipeline state, in order:

| run | accepted | what changed |
|---|---|---|
| 1 | 1/6 | chunking + quote gates only; every rejection an invented wikilink |
| 2 | 3/5 | + `candidate_stems()` allow-list, `demote_broken_links()` |
| 3 | 7/8 | + `normalize_quote_style()`, unified `finalize_page()` |
| 6 | 1/3 | **unseen pages** — the 7/8 was a lucky sample |
| 7 | 1/2 | + `rag_candidates()`; fixed a welding report from 1 link to 4 |

**Roughly 60%, and it was variable until temperature was fixed.**

### Temperature: the hypothesis that was wrong

Run-to-run variance was the dominant cost at 0.2 — the same page gave 2 valid
links then 1, with numeric specifics swinging 2 → 27. The obvious fix was to
lower temperature, so 0.1 was measured against the same pages.

**It did not work.** At 0.1 the same page still produced 0 specifics in one run
and 22 in the next — the same spread. Temperature was not the cause.

The actual cause: a chunked page makes **~7 separate generations** in
`digest_source()` before the page-writing call, and their variation compounds.
Reducing per-call temperature does not remove compounding across calls.

**0.0 is byte-identical on a single-call page — and NOT on a chunked one.**
Measured: a 7-chunk page produced 3080 chars / 1 link in one run and 5799 chars /
3 links in the next, at temperature 0.0.

Greedy decoding fixes the *sampling*, not the *logits*. Confirmed in the server
log: **`n_slots = 4`**. Requests round-robin across four slots, each holding its
own KV cache state, which changes floating-point reduction order between calls.
A chunked page makes eight sequential calls (7 digests + 1 page) and the
differences compound.

So a dry run is predictive for short single-call sources and only indicative for
chunked ones. **Do not read one dry run of a long PDF as what the worker will
write.** The fix is `lms load ... --parallel 1`, which sets `n_slots = 1` so every call
lands on the same slot with the same cache state. Costs nothing here: the
pipeline is already sequential.

Sample size throughout is small; do not read a single run as the rate.

The dominant residual failure is the **>=2 wikilink bar** — not quotes, not shape,
not accuracy. Some sources genuinely cannot meet it: a social media post with
its only topic already linked, `related: []`, and no inbound graph
edges has exactly one honest link available, and is correctly rejected rather
than padded.

### Safe to run unattended vs. high-yield — different questions

Every observed failure mode is a **rejection**, not a corruption. Fabricated
quotes are pruned, invented links demoted, malformed frontmatter repaired, and a
page failing any gate is logged and left untouched. The worst case of an
overnight run is fewer pages than hoped, not false ones — subject to the
paraphrase caveat below.

## 7. Residual risk

**Only quotes are verifiable.** Prose claims in Summary bullets are not, and the model
errs there — it attributed *Homo duplex* to Du Bois when the term is Durkheim's.
Quote fabrication is solved; factual drift in paraphrase is not. A page whose Key
ideas must be trustworthy without a human reading the source needs Claude.

### The attribution gate: three units, only one worked

`unsupported_claims()` checks that a figure's **own sentence in the source**
names one of the subjects the claim names. Getting there took three attempts,
and the first two passed the very error they were built to catch:

| attribution unit | outcome |
|---|---|
| the 8000-char chunk | **failed** — the chunk holding Croatia's `70-100` also mentioned the LGMSV somewhere in its 8000 chars, so co-occurrence passed |
| the section span | **partly** — caught `70-100`, missed `18.77` attributed to Nuevo León, because Chihuahua and Nuevo León share a section |
| **the figure's own sentence** | catches all three measured misattributions with no false alarms |

**Flag only when the figure's own sentence names a DIFFERENT proper subject**,
and only when that holds for *every* occurrence of the figure. "Attributed to
something else" is the signal; "not confirmed in this sentence" is not. Measured
cost of getting this wrong: a run rejected 2/2 pages on four false positives and
zero real errors.

Three things the real text forced, none visible from a synthetic fixture:

- **Spelled-out ranges.** The model wrote *"entre 70 y 100 horas"* instead of
  `70-100`, which split into bare `70` and `100` — figures so common they match
  almost any sentence. That rephrasing shipped the misattribution a **third**
  time. `SPELLED_RANGE` normalises it back.
- **Table labels.** `pdftotext` linearises a table as `croacia` / `70-100 horas
  en escuela de manejo` — separate blocks. Judged as separate sentences, every
  table figure looks subject-less. Fragments under 5 words are merged into what
  follows.

The window is **0 sentences**, deliberately. `±1` was measured and let the real
errors through: the sentence before the `18.77` one reads *"nuevo león, sonora y
chihuahua presentaron los mayores índices"*, which handed the claim the wrong
state's name. The cost is rejecting honest claims whose subject sits in the
previous sentence — the right way to fail here, since a rejection is a missing
page and a false page is a cited one.

- **Language.** The page says `Croatia`, the Spanish source says `Croacia`. An
  exact match rejected a correct claim, so a subject also matches on a 4-char
  prefix.
- **Page citations.** `(p. 67)` was read as a claim figure and rejected a correct
  page twice in one run. `PAGE_REF` strips citations before figures are extracted.
- **Sentence-initial capitals count.** Skipping position 0 — the obvious way to
  avoid treating the first word as a subject — blinded the gate to linearised
  table rows (`Croacia 70-100 horas…`), which is exactly where misattribution
  lives.

### What it does not catch

- **Claims with no figure.** A page swapped `Noruega` for `México` in prose;
  nothing mechanical sees that.
- **Fabricated counts whose bare number exists somewhere.** Measured on an
  accepted page: *"20 entidades no armonizadas con la LGMSV"* — `20 entidades`
  appears nowhere in the source, but bare `20` does, so both figure gates pass.
  Short common numbers cannot be gated without rejecting most honest pages.
- **Paraphrase drift.** The source says walking groups *increase walking* by
  30–60 min; the accepted page says they increase *MVPA*. Same figure, quietly
  different claim.

### Self-verification does not work with this model

`verify_claims()` asks the model whether each Summary bullet is entailed by its own
passage — in principle the only check that can see a *reversed* claim. It is
**`VERIFY_CLAIMS = False`** by default, on evidence:

> On the one page where it ran for real, it passed Summary bullets asserting Zacatecas
> `0.42` (source: `0.24`), Nuevo León `18.77` (source: **Chihuahua**), and
> *Noruega, Japón y Alemania* (source: **México**, Japón y Alemania).
> **4 false claims, 0 flagged.**

The verifier is the same 24B model that produced the errors. It doubles runtime
and bought nothing measurable. The harness is kept because it is reusable with a
stronger verifier; the local model is not one.

### Section labelling helped, and did not close the hole

Hand-checked on `santos-2024-educacion-vial-mexico` after the change
(2026-07-22). Both of these are on **the same page**:

> ✅ "Croatia mandates 70–100 hours of combined theoretical and practical
> training, while Australia requires 120 hours of supervised driving experience"

Correct, and correctly attributed — this is the exact sentence that previously
read *"Licensing requirements vary across states; for example, 70–100 hours … are
mandated"*, i.e. assigned to Mexican states.

> ❌ "The legal framework under the 2022 LGMSV mandates 70–100 hours of education
> for license acquisition"

`70-100` occurs **exactly once in the whole document**, attached to Croatia. The
LGMSV mandates no such thing.

**Conclusion: the model can now attribute correctly and still does not do so
reliably.** Naming the subject in the notes makes the right answer available; it
does not make the model use it. Do not read the fixed bullet as the fix working.

### A second, distinct failure: inverted polarity

The same page reported:

> "states like Chiapas (0.55) and Oaxaca (0.42) report **higher** rates compared
> to Zacatecas (0.24), warranting targeted interventions"

The source says those five states `se distinguen por reportar las tasas más
bajas de accidentes` — **the lowest** rates. All three figures are correct and
all three are genuinely in the source; the *meaning* is reversed, so the page
recommends intervention in the safest states.

This is not misattribution and no proposed gate addresses it. Numbers can be
verified; the predicate attached to them cannot.

**Depth still trails Claude** on dense material: 6 numeric specifics against 110
on one philosophy paper, though on a health-policy paper it reached 48 against 49.

**A vault-wide quote audit does not work.** Comparing existing Claude-written
pages against `pdftotext` output flags ~42% of them, because Claude read those
PDFs through a different extractor — its verbatim quotes legitimately differ in
whitespace and hyphenation. Genuine local-model quotes score 1.00 on the same
metric because the model copies from the very text being compared. The gate is
sound *inside this pipeline* and invalid as a vault audit.

## 8. Fixed along the way

Five bugs that predate the gate work, recorded because each was silent:

- **The run loop sat at module scope**, so `import local_night_worker` *started
  the worker*. Only the presence of `STOP_LOCAL` stopped it — and the documented
  first step of a real run is to delete `STOP_LOCAL`. Both `dryrun_local.py` and
  `test_local_gates.py` import this module and both claim to write nothing to the
  vault; that claim was false the moment `STOP_LOCAL` went away. Now wrapped in
  `main()` behind `if __name__ == "__main__"`.
- **`SOURCE_HINTS` was dead code.** `kind` was threaded through `source_kind()` →
  `digest_source()` → `digest_prompt()`, and `digest_prompt()` never referenced
  it. The per-source-type guidance described in §3 had never reached the model.
  Now interpolated into the digest prompt.
- **`ROOTS` named folders that do not exist** (`source-drafts`, `sources-zotero`),
  so `next_claimed_page()` returned `None` immediately and the worker exited
  reporting *"all pages done"* without ever opening a page. Now vault-relative
  (`akira/sources`), non-existent roots are skipped, and an empty result is
  logged rather than treated as success. 243 pages discoverable, previously 0.
- **`pick_model()` ignored `rag.toml`** and took whatever model the API listed
  first — not necessarily the one loaded.
- **`LM_BASE` used `localhost`**, which can resolve to `::1` while LM Studio
  binds IPv4.

## 9. Running it

```bash
# QA first - writes nothing, uses the same finalize_page() as the worker.
# Pages it would have written land in logs/dryrun/ for inspection.
python scripts/dryrun_local.py --sample 6
python scripts/dryrun_local.py <stem>

# then, for real
python workers/local_night_worker.py
```

`--sample N` spreads the sample across attachment types (pdf/html/pptx) so one
format cannot hide a failure in another.

Stop with **Ctrl+C** or by creating `STOP_LOCAL` in the repo root. A crashed run
leaves a claim file in `.claims/` — delete stale ones before restarting.

The worker writes `STOP_LOCAL` itself when it finds no work, and refuses to
start while it exists. Delete it before a new run.

Rejected pages are logged with a reason and **left untouched**, then skipped for
the rest of the run so the worker does not loop on them.
