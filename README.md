# Akira — an Obsidian-based Second Brain, maintained by AI agents

Akira is a template for an **Obsidian-based Second Brain** with **RAG and Zotero integration**: a plain-markdown vault built and maintained by **local and cloud AI agents** (Claude Code sessions and local LM Studio models) plus **deterministic Python scripts that handle everything mechanical — minimizing token requirements** by reserving the LLM for judgment calls only. The vault is queryable locally via a RAG store (SQLite + LM Studio embeddings, exposed as an MCP server), and Zotero is the sole source-ingest pipeline.

<img width="1286" height="781" alt="image_2026-07-17_233204670" src="https://github.com/user-attachments/assets/e010ac74-4821-4af2-b809-01a004cf04ac" />

> **Updated December 2026:** one page format for the whole vault, search over the full original documents, no Better BibTeX needed, and a template that works from a fresh clone. See [what changed](../../releases/tag/v2026.12).

Four principles (full spec in [`MD/AKIRA-V3.md`](MD/AKIRA-V3.md)):

1. **Script-first** — anything mechanical (scanning, linking, indexing, auditing) is a script in `scripts/`. AI is used only where judgment is irreducible: writing prose, deciding merges, evaluating scope.
2. **Zotero-only sourcing** — Zotero is the sole ingest path for source material (`scripts/zotero_sync.py`).
3. **RAG store as first-class citizen** — the vault is searchable on your own computer, by meaning and by exact word, and so are the full originals behind it. The index is rebuilt as part of normal maintenance.
4. **One page format**: every information page follows [`MD/STYLE-GUIDE.md`](MD/STYLE-GUIDE.md), checked by `scripts/audit_page_quality.py`. The model is a Wikipedia article: a definition first, headings that name their content, and a reference for every claim.

## Repository layout

```
├── MD/            ← spec + agent work orders (the "prompts" agents run from)
│   ├── AKIRA-V3.md        ← canonical spec: folders, names, tags, rules
│   ├── STYLE-GUIDE.md     ← how every page is built and written
│   ├── SOURCES.md         ← sourcing spec (Zotero pipeline)
│   ├── FILL-SOURCES.md    ← work order: fill source stubs into full pages
│   ├── BUILD-TOPICS.md    ← work order: cluster sources into topic pages
│   ├── BUILD-CONCEPTS.md  ← work order: write concept pages from a topic
│   ├── BUILD-PEOPLE.md    ← work orders: entity pages (people/organizations/places)
│   ├── BUILD-ORGANIZATIONS.md
│   ├── BUILD-PLACES.md
│   ├── BUILD-EXHIBITIONS.md
│   └── LOCAL-PIPELINE.md  ← how the local model fills pages, and what it is not trusted with
├── scripts/       ← deterministic tooling (see USAGE.md)
├── workers/       ← unattended overnight agent loops
├── settings/
│   └── core/      ← rag.toml is THE config (paths, models); tags.md is the tag registry
├── akira/         ← the vault: empty folders and page templates. Your notes are gitignored
└── rag_store/     ← SQLite search index (gitignored, built by the scripts)
```

## Quick start

1. Clone the repo and install the Python packages: `pip install numpy requests pyyaml "mcp<2" pypdf pymupdf python-pptx beautifulsoup4`. Then open `akira/` (the inner folder, not the repo root) in Obsidian.
2. Edit **`settings/core/rag.toml`**: set `repo_path` and `vault_path` to your clone, `storage_path` to your Zotero `storage` folder, and the embedding model to one you have in LM Studio. Every script reads its paths from this file. The `MD/` work orders use `C:\path\to\...` as a placeholder for the same folders.
3. Bring in your library: `python scripts/zotero_export_from_db.py` reads a copy of Zotero's database, and `python scripts/zotero_sync.py` lists what it would create. Add `--collection "name"` for one collection and `--live` to write the source stubs.
4. Fill sources: run a Claude Code session with the `MD/FILL-SOURCES.md` work order — or let `workers/night_worker.py` do it unattended overnight.
5. Build the graph: `BUILD-TOPICS.md` → `BUILD-CONCEPTS.md`, with `scripts/find_missing_pages.py` catching broken wikilinks and `scripts/audit_page_quality.py` checking the format.
6. Index and search: `python scripts/rag_index.py --live` for the notes and `python scripts/rag_originals.py --live` for the full originals, then `python scripts/rag_search.py "your question"`. Hook `scripts/akira_mcp.py` into Claude Code or LM Studio to ask your vault questions in a chat.

## How the Zotero integration works

Two phases touch Zotero differently, and neither one writes to it:

1. **Ingest (metadata → stubs), scripted, zero tokens.** `zotero_export_from_db.py` writes your items, authors, citation keys, files and collections to a JSON file. `zotero_sync.py` reads it and writes one stub page per item — author-year-title filename, Zotero storage key, attachment path, APA 7 citation — plus a ledger, so reruns skip existing items. A Better BibTeX JSON export works too: point `[zotero] export_path` at it.
2. **Fill (content → full pages), agents read Zotero directly.** The agent takes the `zotero-key` from a stub's frontmatter and reads Zotero's own data folder — first the `.zotero-ft-cache` full-text extract inside `storage/{KEY}/` (covers PDFs and HTML snapshots, but stops at 100 pages), then the file itself with `pymupdf`, and finally visual page reading for image-only scans (`split_pdf.py` chunks oversized ones). No export or API involved.

**Requirements:** Python 3.11+, [Claude Code](https://claude.com/claude-code), [LM Studio](https://lmstudio.ai) with an embedding model, [Zotero](https://zotero.org), [Obsidian](https://obsidian.md) for browsing. Better BibTeX is optional.

See **[USAGE.md](USAGE.md)** for the full script reference and the agent workflow.

## License

MIT: you can use, change and share this template as long as you keep the copyright notice.
