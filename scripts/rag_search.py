"""Search Akira by meaning and by exact words: the notes, and the original documents behind them.

Usage:
    python scripts/rag_search.py "How does Braidotti connect to posthumanism?"
    python scripts/rag_search.py "query" --also "consulta en español" -k 10
    python scripts/rag_search.py --self-test
"""
import argparse
import re
import sys
from itertools import zip_longest

import numpy as np
import requests

import rag_utils as U

# Windows consoles default to cp1252: vault text with ⇄, →, etc. would crash print(). Show '?' instead.
sys.stdout.reconfigure(errors="replace")

_CACHE: dict = {}
WORD_SLOTS = (3, 5)  # places (from 0) given to the best exact-word hits; the rest is ordered by meaning
ONE_WORD_SLOTS = (0, 1)  # a single word is usually a name or a term: exact hits go first


def _load(cfg):
    key = cfg["vault"]["repo_path"]
    if key not in _CACHE:
        con = U.open_db(cfg)
        notes = con.execute(
            "SELECT c.rowid, c.page_stem, c.path, c.section, c.text, p.type, p.status, p.title, c.embedding"
            " FROM chunks c JOIN pages p ON p.stem = c.page_stem").fetchall()
        if not notes:
            sys.exit("RAG store is empty — run: python scripts/rag_index.py --live")
        passages = con.execute(
            "SELECT s.id, s.stem, s.loc, s.text, p.title, o.file, s.embedding FROM passages s"
            " JOIN originals o ON o.stem = s.stem JOIN pages p ON p.stem = s.stem").fetchall()
        dim = int(dict(con.execute("SELECT key, value FROM meta"))["embedding_dim"])
        mats = [np.frombuffer(b"".join(r[-1] for r in rows), dtype=kind).reshape(len(rows), dim).astype(np.float32)
                for rows, kind in ((notes, np.float32), (passages, np.float16))]
        _CACHE[key] = (con, notes, mats[0], passages, mats[1])
    return _CACHE[key]


def _words(text):
    """An FTS5 query: any of the words, each quoted so that punctuation cannot break the syntax."""
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(re.findall(r"\w+", text.lower())) if len(w) > 2)


def _query_vectors(queries, cfg, embed_fn):
    """None when LM Studio is closed: the search then goes on with exact words only."""
    try:
        return (embed_fn or U.embed_texts)(queries, cfg, cfg["lmstudio"].get("query_prefix", "query: "))
    except (requests.RequestException, OSError):
        return None


def _by_meaning(rows, mat, vector, group):
    return _unique(rows, np.argsort(-(mat @ vector)), group)


def _by_words(con, table, rows, query, group):
    if not _words(query):
        return []
    place = {r[0]: i for i, r in enumerate(rows)}
    weights = "bm25(chunks_fts, 4.0, 1.0)" if table == "chunks_fts" else "bm25(passages_fts)"
    hits = con.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY {weights}", (_words(query),))
    return _unique(rows, (place[h] for h, in hits if h in place), group)


def _unique(rows, order, group, limit=50):
    """Best row of each group, in order. Groups: one per note, or one per text when a book is behind two notes."""
    out, seen = [], set()
    for i in order:
        if group(rows[i]) not in seen:
            seen.add(group(rows[i]))
            out.append(rows[i])
            if len(out) == limit:
                break
    return out


def _insert(order, extra, slots, group):
    """Put the best `extra` rows that are not already above at the given places."""
    out = list(order)
    for at in slots:
        above = {group(r) for r in out[:at]}
        row = next((r for r in extra if group(r) not in above), None)
        if row is None:
            break
        out = [r for r in out if group(r) != group(row)]
        out.insert(at, row)
    return out


def search(query, cfg, k=10, embed_fn=None):
    """The k notes that answer best, each with its best piece. English or Spanish; English finds slightly more."""
    con, notes, mat, _, _ = _load(cfg)
    group = lambda r: r[1]
    vectors, words = _query_vectors([query], cfg, embed_fn), _by_words(con, "chunks_fts", notes, query, group)
    slots = ONE_WORD_SLOTS if len(query.split()) == 1 else WORD_SLOTS
    ranked = words if vectors is None else _insert(_by_meaning(notes, mat, vectors[0], group), words, slots, group)
    return [{"stem": r[1], "path": r[2], "section": r[3], "text": r[4], "type": r[5], "status": r[6], "title": r[7]}
            for r in ranked[:k]]


def search_originals(query, cfg, k=6, embed_fn=None, also="", stem=""):
    """The k best passages of the original documents, with the page or minute. `also`: the question in Spanish,
    for the originals written in it. `stem` limits the search to one source."""
    con, _, _, rows, mat = _load(cfg)
    if stem:
        keep = [i for i, r in enumerate(rows) if r[1] == stem]
        rows, mat = [rows[i] for i in keep], mat[keep]
    group = lambda r: r[3]
    vectors = _query_vectors([query], cfg, embed_fn)
    lists = [] if vectors is None or not rows else [_by_meaning(rows, mat, vectors[0], group)]
    lists += [_by_words(con, "passages_fts", rows, q, group) for q in (query, also) if q.strip()]
    turns = [r for turn in zip_longest(*lists) for r in turn if r is not None]
    ranked = _unique(turns, range(len(turns)), group)
    return [{"stem": r[1], "loc": r[2], "text": r[3], "title": r[4], "file": r[5]} for r in ranked[:k]]


def neighbors(stem, cfg):
    con = _load(cfg)[0]
    out = [{"stem": t, "relation": r} for t, r in con.execute(
        "SELECT DISTINCT to_stem, relation_type FROM edges WHERE from_stem=?", (stem,))]
    inn = [{"stem": f, "relation": r} for f, r in con.execute(
        "SELECT DISTINCT from_stem, relation_type FROM edges WHERE to_stem=?", (stem,))]
    return {"outbound": out, "inbound": inn}


# Replace with questions about your own pages: question -> stem that has to be in the results.
SELF_TEST = {
    "What is posthumanism?": "posthumanism",
    "¿Quién es Rosi Braidotti?": "rosi-braidotti",
}


def self_test(cfg):
    failures = []
    for q, expected in SELF_TEST.items():
        stems = [d["stem"] for d in search(q, cfg)]
        ok = expected in stems
        print(f"{'PASS' if ok else 'FAIL'}  {q!r} -> expected {expected}, got {stems}")
        if not ok:
            failures.append(q)
    if failures:
        sys.exit(f"{len(failures)} self-test question(s) failed")
    print("self-test: all passed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Search the Akira RAG store")
    ap.add_argument("query", nargs="?", help="question text")
    ap.add_argument("-k", type=int, default=10)
    ap.add_argument("--also", default="", help="the same question in Spanish, for the originals")
    ap.add_argument("--source", default="", help="search only inside this source's original")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    config = U.load_config()
    if args.self_test:
        self_test(config)
    elif args.query:
        if not args.source:
            for d in search(args.query, config, k=args.k):
                print(f"- {d['path']} :: {d['section']}")
                print(f"  {d['text'][:200].replace(chr(10), ' ')}")
        print("\nIn the originals:")
        for d in search_originals(args.query, config, k=args.k, also=args.also, stem=args.source):
            print(f"- {d['stem']} :: {d['loc']}\n  {d['text'][:300]}")
    else:
        ap.print_help()
