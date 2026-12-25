"""QA dry run for the local fill pipeline. WRITES NOTHING TO THE VAULT.

Runs real source pages through the exact path `local_night_worker.py` uses -
extract, strip references, chunked digest with per-chunk quote filtering, page
write, then `finalize_page()` - and reports WOULD WRITE / REJECTED with the
reason, plus a comparison against the page currently in the vault.

    python scripts/dryrun_local.py <stem> [<stem> ...]
    python scripts/dryrun_local.py --sample 6 [--seed 3]

Output pages are written to `logs/dryrun/` so you can read what would have been
committed instead of trusting the summary.
"""
import pathlib, random, re, sys, time

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "workers"))
import local_night_worker as W          # noqa: E402

SRC = REPO / "akira" / "sources"
OUT = REPO / "logs" / "dryrun"


def key_ideas(t):
    return t.split("## Summary")[1].split("\n## ")[0] if "## Summary" in t else ""


def make_draft(orig):
    """Reconstruct the stub the worker would have been handed."""
    d = orig.split("## Summary")[0]
    d += "## Summary\n\n- TODO\n\n## Quotations\n\n- TODO\n\n## See also\n\n- TODO\n"
    return d.replace("type: source", "type: source\nstatus: draft")


def run(stem):
    page = SRC / f"{stem}.md"
    if not page.exists():
        return dict(stem=stem, verdict="SKIP (no such page)")
    orig = page.read_text(encoding="utf8")

    t0 = time.time()
    src = W.extract_text(orig)
    if not src or len(src.strip()) < 200:
        return dict(stem=stem, verdict="SKIP (no extractable text)")

    cut = W.strip_references(src)
    kind = W.source_kind(orig)
    digest, sections = (W.digest_source(src, kind=kind)
                        if len(src) > W.DIGEST_MIN_CHARS else (None, None))
    t_dig = time.time() - t0

    draft = make_draft(orig)
    reply, rep = W.fill_page(draft, src, digest, stem, attempts=2, sections=sections)
    secs = time.time() - t0

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{stem}.md").write_text(reply, encoding="utf8")

    return dict(
        stem=stem,
        verdict="WOULD WRITE" if rep["accept"] else "REJECTED: " + W.reject_reason(rep),
        src=len(src), cut=len(cut), chunks=len(W.chunk_text(cut)),
        digest=len(digest) if digest else 0,
        t_digest=round(t_dig), t_total=round(secs),
        ideas=len(re.findall(r"^- ", key_ideas(reply), re.M)),
        ideas_ref=len(re.findall(r"^- ", key_ideas(orig), re.M)),
        specifics=len(re.findall(r"\d", key_ideas(reply))),
        specifics_ref=len(re.findall(r"\d", key_ideas(orig))),
        links=reply.count("[["), links_ref=orig.count("[["),
        quotes=len(W._quote_spans(reply)),
        quotes_dropped=rep["dropped"], links_demoted=rep["demoted"],
        unsupported=len(rep.get("unsupported", [])),
    )


def pick_sample(n, seed=0):
    """A spread across attachment types, so one format can't hide a failure.

    Seeded so a run is reproducible; pass --seed to sweep different pages.
    """
    by_kind = {}
    for p in sorted(SRC.glob("*.md")):
        t = p.read_text(encoding="utf8", errors="ignore")
        m = re.search(r"^attachment:\s*(.+)$", t, re.M)
        if not m:
            continue
        ext = pathlib.Path(m.group(1).strip().strip('"')).suffix.lower()
        by_kind.setdefault(ext, []).append(p.stem)
    rng, out, kinds = random.Random(seed), [], sorted(by_kind, key=lambda k: -len(by_kind[k]))
    while len(out) < n and kinds:
        for k in list(kinds):
            if not by_kind[k]:
                kinds.remove(k); continue
            out.append(by_kind[k].pop(rng.randrange(len(by_kind[k]))))
            if len(out) == n:
                break
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--sample"]:
        seed = int(args[args.index("--seed") + 1]) if "--seed" in args else 0
        stems = pick_sample(int(args[1]) if len(args) > 1 and args[1].isdigit() else 6, seed)
        print(f"sample (seed {seed}):", ", ".join(stems))
    else:
        stems = args
    if not stems:
        print(__doc__)
        raise SystemExit(2)

    rows = []
    for stem in stems:
        r = run(stem)
        rows.append(r)
        print(f"\n=== {r['stem']} ===")
        for k, v in r.items():
            if k != "stem":
                print(f"   {k:15} {v}")
        sys.stdout.flush()

    ok = sum(1 for r in rows if r.get("verdict") == "WOULD WRITE")
    print("\n" + "=" * 78)
    print(f"WOULD WRITE {ok}/{len(rows)}     nothing was written to the vault")
    print(f"pages for inspection: {OUT}")
    for r in rows:
        print(f"  {r['stem'][:46]:48} {r.get('verdict')}")
