# Usage Guide

Two halves: **deterministic scripts** (this file, first part) and **agent workflows** (second part). The rule from the spec: scripts do everything mechanical; agents only write prose and make judgment calls.

Conventions shared by most scripts:

- **Dry-run by default, `--live` to write.** Run without flags first, read the report, then rerun with `--live`.
- All paths come from `settings/core/rag.toml` — configure that once.
- Run from the repo root: `python scripts/<name>.py`.

## Scripts

### Ingest (Zotero → vault)

| Script | What it does |
|---|---|
| `zotero_export_from_db.py` | Run it first. Copies Zotero's database, reads the copy and writes `rag_store/bbt-export.json`, in the same shape as a Better BibTeX JSON export. Zotero can stay open. |
| `zotero_sync.py` | The **only** source ingest path. Reads that file (`[zotero] export_path` in `rag.toml`), skips items that already have a page, writes a source stub per new item and logs it. `--collection "name"` limits it to one Zotero collection, `--self-test` checks it. Metadata only — agents read the actual PDFs/snapshots straight from Zotero's storage folder during filling (see README, "How the Zotero integration works"). |

### Wikipedia → Zotero

| Script | What it does |
|---|---|
| `wikipedia_to_zotero.py` | Saves Wikipedia articles in Zotero, with their citation and a snapshot of the page. Give it titles, or look for candidates with `--search` or `--category` and `--list-only`; `--compare` says which language has the longer article. Zotero must be open. |

### Graph maintenance

| Script | What it does |
|---|---|
| `find_missing_pages.py` | Lists wikilinks that point to no existing file. |
| `build_index.py` | Regenerates `akira/indexes/index.md`: every non-archived page grouped by category, sorted by stem (`--selftest` checks it). |
| `audit_page_quality.py` | Audits every page against `MD/STYLE-GUIDE.md` (`--page <stem>` for one page); writes a tiered worklist (fail-hard / fail-soft / stub / pass). Feeds the LM Studio batch runners below. `--self-test` checks it. |
| `cite.py` | Turns `[@source-stem\|p. 12]` into numbered notes, writes the References section, and checks that the page exists in the original and that each quotation is on it: `python scripts/cite.py <stem>`. |

### RAG (local search)

| Script | What it does |
|---|---|
| `rag_index.py` | Builds/updates the index of the wiki notes (pages, edges, chunks + embeddings, exact words). `--live` incremental, `--rebuild --live` from scratch. |
| `rag_originals.py` | Indexes the full original of each source: PDF, slides, web pages and transcripts, with page, slide or minute. Dry run by default, `--live`, `--self-test`. |
| `rag_search.py` | Searches by meaning and by exact word, in the notes and in the originals. `-k N`, `--also "consulta en español"`, `--source stem`, `--self-test`. |
| `rag_utils.py` | Shared library (config loading, chunking, LM Studio client). Not run directly. |
| `akira_mcp.py` | MCP server exposing search and reading, of the notes and of the originals, to Claude Code, LM Studio or any MCP client. Only write path is saving query pages to `queries/`, when the user asks. |

### Local tooling (LM Studio, Whisper, PDFs)

| Script | What it does |
|---|---|
| `lm.py` | One-shot prompt to LM Studio: `python scripts/lm.py "prompt"` or pipe a file in. |
| `split_pdf.py` | Splits a big PDF into chunks that fit Claude's Read tool limits (20MB / 20 pages) — `python scripts/split_pdf.py "big.pdf"` writes `_partNN-of-MM.pdf` files next to the source. Used during source filling when an attachment is too large to read whole. Needs `pypdf`. |
| `transcribe_media.py` | Transcribes audio/video to `.txt` with Whisper on CUDA — `python scripts/transcribe_media.py "folder/of/videos"` writes one transcript per file into `<src>/transcripts/`. Skips files already done, so rerun it when new videos land. Auto-detects language unless you pass `--language es`. Output is a raw transcript, not a vault page: hand it to an agent (or `lm.py`) to write the note. Needs `uv tool install whisper-ctranslate2 --with nvidia-cublas-cu12 --with nvidia-cudnn-cu12` and ffmpeg; `--device cpu --compute-type int8` if there's no NVIDIA GPU. |
| `lmstudio_rewrite.py` | Rewrites pages to the page format with a local model — `--from-audit DIR` picks batches from `audit_page_quality.py`'s worklist, or pass `--files` / `--list`. **You must supply `settings/lmstudio-rewrite-prompt.md`** (not shipped): a markdown file with a `## SYSTEM PROMPT` heading followed by a fenced code block holding the rewrite system prompt. |
| `lmstudio_run.py` / `lmstudio-v2-run.py` | One-command batch runners: rewrite → verify → repeat. v2 adds live progress. |
| `dryrun_local.py` | Shows what `local_night_worker.py` would write for some pages (`--sample 6`), without touching the vault. |
| `test_local_gates.py` | Tests the checks that a page from the local model has to pass. Needs no model and no vault. |

## Agent workflow (Claude Code)

The `MD/` files are **work orders**: self-contained instructions a fresh Claude Code session executes. The pattern — start a session in the repo root and say *"Read MD/FILL-SOURCES.md and execute it"* (or BUILD-TOPICS, BUILD-CONCEPTS, BUILD-EXHIBITIONS). Each order tells the agent which spec sections to read, what the page shape is, and where the boundaries are. `MD/AKIRA-V3.md` is the canonical spec everything defers to, and `MD/STYLE-GUIDE.md` says how every page is written.

The build sequence for a new vault:

1. **FILL-SOURCES** — turn each Zotero stub into a full source page (lead, summary, quotations). The agent reads Zotero's storage folder directly — `.zotero-ft-cache` full text first, visual PDF reading for image-only scans — no export involved in this phase.
2. **BUILD-TOPICS** — cluster sources into topic pages with a synthesis paragraph.
3. **BUILD-CONCEPTS** — per topic, write concept pages for the distinct ideas its sources actually develop. One topic per session.
4. **BUILD-PEOPLE / BUILD-ORGANIZATIONS / BUILD-PLACES** — per topic, write the entity pages its sources actually ground: people, organizations, places. Same session shape as BUILD-CONCEPTS; all three log to `MD/ENTITY-LOG.md`.
5. **BUILD-EXHIBITIONS** — curated trails through the graph.

After any agent session, run the maintenance loop: `audit_page_quality.py` → `find_missing_pages.py` → `build_index.py` → `rag_index.py --live`, and `rag_originals.py --live` when there are new sources.

### Unattended overnight runs (`workers/`)

| Worker | What it does |
|---|---|
| `night_worker.py` | Launches Claude Code sessions back-to-back: phase 1 fills TODO sources, phase 2 builds concepts one topic per session. Parses Claude's rate-limit message and sleeps until reset instead of dying. Runs with `--dangerously-skip-permissions` — only use on a machine/repo you fully trust, since all approval gates are off. |
| `local_night_worker.py` | Same phase-1 work but via a local LM Studio model — no Claude usage consumed. Chunks long sources into a digest rather than truncating them, and gates every page before writing: quotes must appear verbatim in the source, wikilinks must resolve to real stems, shape must match the page format. A page failing any gate is logged and **left untouched**. Handles PDF, HTML and PPTX; skips image-only PDFs (they need visual reading, left for Claude). **Read [`MD/LOCAL-PIPELINE.md`](MD/LOCAL-PIPELINE.md) before running it** — it documents the gates, the LM Studio settings that actually work, and what the local model is deliberately not trusted to do. |
| `worker_common.py` | File-lock library (`.claims/`, one lock file per page stem) so both workers can run simultaneously without redoing each other's pages. |

Stop a worker with **Ctrl+C**, or by creating a file in the repo root: `STOP` for `night_worker.py`, `STOP_LOCAL` for `local_night_worker.py`. Each worker also writes its own file when nothing is left to do, so delete it before the next run. A crashed worker leaves its claim file behind — delete stale files in `.claims/` before restarting.
