"""Wikipedia -> Zotero, via Citoid + the local connector endpoint.

No extractor here: Wikipedia's Citoid API runs Zotero's own translators server-side and
returns a finished Zotero item, which we hand to the same 127.0.0.1:23119 endpoint the
browser connector uses. Items land in whatever collection is selected in Zotero, so open
Zotero and click your target collection first.

Does NOT write vault stubs or ledger rows -- scripts/zotero_sync.py stays the only ingest
path (AKIRA-V3.md 5). After importing: re-export Better BibTeX, run zotero_sync.py.

Usage:
    python scripts/wikipedia_to_zotero.py <url|title> [<url|title> ...]
    python scripts/wikipedia_to_zotero.py Minimalismo es:Meximalismo --lang es
    python scripts/wikipedia_to_zotero.py --search "lean startup" --list-only
    python scripts/wikipedia_to_zotero.py --category Brutalist_architecture --list-only
    python scripts/wikipedia_to_zotero.py < kept.txt        # stdin when no args
    python scripts/wikipedia_to_zotero.py --self-test
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

CONNECTOR = "http://127.0.0.1:23119/connector"
UA = "akira-wikipedia-to-zotero/1.0"
ITEM_KEY = "akira-item"  # connector key linking saveItems to its saveSingleFile follow-up


def _get_json(url: str, tries: int = 6) -> dict | list:
    """Citoid burst-limits hard, so 429 is the normal case for any real batch, not an
    exceptional one. Measured: a 34-item run 429s at ~10 requests, and blocks can outlast 7s.
    Honors Retry-After when sent, else exponential backoff (1,2,4,8,16s). --delay paces
    requests to avoid tripping it in the first place."""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == tries - 1:
                raise
            retry_after = (e.headers or {}).get("Retry-After", "")
            wait = int(retry_after) if retry_after.isdigit() else 2 ** attempt
            time.sleep(min(wait, 30))
    raise RuntimeError("unreachable")


def normalize(arg: str, lang: str) -> tuple[str, str]:
    """(url, lang) from a full Wikipedia URL, a bare title, or an 'es:Title' prefix."""
    arg = arg.strip()
    if arg.startswith(("http://", "https://")):
        host = urllib.parse.urlparse(arg).hostname or ""
        if not host.endswith("wikipedia.org"):
            raise ValueError("not a wikipedia.org URL")
        return arg, host.split(".")[0]
    # 'es:Title' overrides --lang for this item only. Guard against 'Foo: bar' titles.
    if len(arg) > 3 and arg[2:3] == ":" and arg[:2].isalpha() and not arg[3:4].isspace():
        lang, arg = arg[:2].lower(), arg[3:]
    # ponytail: leave the title unencoded -- citation() percent-encodes the whole URL exactly
    # once. Encoding here too yields %2528, which Citoid's Wikipedia translator does not match
    # (it silently degrades to a generic 'webpage' scrape). Titles containing # or ? are not
    # handled; no Wikipedia article title uses them.
    return f"https://{lang}.wikipedia.org/wiki/{arg.replace(' ', '_')}", lang


def citation(url: str, lang: str) -> dict:
    """Citoid -> a Zotero item, minus its server-side placeholder fields."""
    quoted = urllib.parse.quote(url, safe="")
    data = _get_json(f"https://{lang}.wikipedia.org/api/rest_v1/data/citation/zotero/{quoted}")
    item = data[0] if isinstance(data, list) else data
    item.pop("key", None)
    item.pop("version", None)
    if is_disambiguation(item):
        raise ValueError("disambiguation page — import the specific article instead")
    return item


# ponytail: text heuristic over an extra prop=pageprops call per item. Covers en/es, the two
# languages this library uses; add the API call if a third language starts producing junk.
DISAMBIG = re.compile(r"may refer to|puede referirse a|\(disambiguation\)|\(desambiguación\)", re.I)


def is_disambiguation(item: dict) -> bool:
    """Disambiguation pages are titled like real articles ('Double diamond') and cite as
    encyclopediaArticle, so only the lead text gives them away."""
    return bool(DISAMBIG.search(item.get("title", "") + " " + item.get("abstractNote", "")[:120]))


def candidates(mode: str, query: str, lang: str, limit: int | None) -> list[str]:
    base = f"https://{lang}.wikipedia.org/w/api.php?action=query&format=json&"
    if mode == "search":
        q = urllib.parse.urlencode({"list": "search", "srsearch": query,
                                    "srlimit": limit or 25})
        return [h["title"] for h in _get_json(base + q)["query"]["search"]]
    q = urllib.parse.urlencode({"list": "categorymembers", "cmtype": "page",
                                "cmtitle": f"Category:{query}", "cmlimit": limit or 500})
    return [h["title"] for h in _get_json(base + q)["query"]["categorymembers"]]


# Spanish prose runs ~15% longer than English for the same content, so parity in bytes means
# en is the fuller article. Only a clear margin justifies switching.
PREFER_OTHER_RATIO = 1.25
COMPARABLE_RATIO = 1.10  # between the two: too close to call from bytes alone, so say so
THIN_BYTES = 8000  # below this, both wikis cover the topic poorly -- cite something else


def pick(primary: int, other: int) -> tuple[str, str]:
    """(lang_key, note) from two byte counts. 0 means the article does not exist.

    ponytail: byte length, not word count -- prop=info returns it in the same batched call as
    the langlinks needed for pairing, where wordcount would cost one search per title. Bytes
    include markup, so this is a proxy, and near the threshold it cannot resolve the call:
    Teresa Margolles at 1.24x is flagged comparable rather than silently decided.
    """
    if not primary and not other:
        return "none", "on neither wiki — not a Wikipedia source"
    # Thinness is a property of the best available article, independent of the comparison --
    # a 3.4K article with no counterpart (SCAMPER) is just as weak a source as a thin pair.
    thin = "thin, consider non-Wikipedia sources" if max(primary, other) < THIN_BYTES else ""
    if not other:
        return "primary", "; ".join(filter(None, ["no es article", thin]))
    if not primary:
        return "other", "; ".join(filter(None, ["es only — no en article", thin]))
    ratio = other / primary
    if ratio >= PREFER_OTHER_RATIO:
        return "other", "; ".join(filter(None, [f"es {ratio:.2f}x richer", thin]))
    if ratio >= COMPARABLE_RATIO:
        return "primary", "; ".join(filter(None, [f"es comparable ({ratio:.2f}x) — skim both", thin]))
    return "primary", thin


def page_info(titles: list[str], lang: str, langlink: str | None = None) -> dict[str, tuple[int, str | None]]:
    """{title: (bytes, counterpart_title)}. One api.php call per 50 titles (anon batch limit).
    langlinks is what makes the pairing correct: 'Ricardo Legorreta' -> 'Ricardo Legorreta Vilchis'."""
    out: dict[str, tuple[int, str | None]] = {}
    for i in range(0, len(titles), 50):
        params = {"action": "query", "format": "json", "prop": "info", "redirects": "1",
                  "titles": "|".join(titles[i:i + 50])}
        if langlink:
            params.update({"prop": "info|langlinks", "lllang": langlink, "lllimit": "500"})
        data = _get_json(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params))
        for p in data["query"]["pages"].values():
            links = p.get("langlinks") or []
            out[p["title"]] = (0 if "missing" in p else p.get("length", 0),
                               links[0]["*"] if links else None)
    return out


def compare(titles: list[str], lang: str = "en", other: str = "es") -> list[dict]:
    """Byte-length comparison across two wikis, so curation can spot the culturally-tied
    topics where the Spanish article is the substantive one (measured: Luis Barragán 1.97x)."""
    primary = page_info(titles, lang, langlink=other)
    counterparts = [ll for _, ll in primary.values() if ll]
    # A topic can exist ONLY in Spanish, and langlinks live on the en page -- so when en is
    # missing there is nothing to follow. Retry those titles verbatim on the other wiki,
    # otherwise es-only subjects are invisible to exactly the search this exists for.
    absent = [t for t, (n, _) in primary.items() if not n]
    secondary = page_info(counterparts + absent, other) if counterparts or absent else {}
    rows = []
    for title, (n, ll) in sorted(primary.items()):
        if not n and not ll:
            ll = title if secondary.get(title, (0, None))[0] else ""
        m = secondary.get(ll, (0, None))[0] if ll else 0
        which, note = pick(n, m)
        rows.append({"title": title, "primary_bytes": n, "other_title": ll or "",
                     "other_bytes": m, "note": note,
                     "pick": {"primary": lang, "other": other, "none": "—"}[which]})
    return rows


def save_payload(item: dict, url: str, session: str, snapshot: bool = True) -> dict:
    item = dict(item, id=ITEM_KEY)
    if snapshot:
        item["attachments"] = [{"title": "Snapshot", "mimeType": "text/html",
                                "url": url, "singleFile": True}]
    return {"items": [item], "uri": url, "sessionID": session}


def _post(path: str, body: dict, timeout: int = 60) -> None:
    req = urllib.request.Request(CONNECTOR + path, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "User-Agent": UA,
        "X-Zotero-Connector-API-Version": "3",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status >= 300:
            raise RuntimeError(f"Zotero returned HTTP {r.status}")


def save(item: dict, url: str, snapshot: bool = True) -> None:
    """saveItems, then (for snapshots) a saveSingleFile keyed to the same session."""
    session = str(uuid4())
    _post("/saveItems", save_payload(item, url, session, snapshot))
    if snapshot:
        # ponytail: empty snapshotContent makes Zotero fetch the page itself, which is both
        # less work here and a better capture than posting raw HTML -- measured on one
        # article, Zotero's own fetch inlines resources (621KB) where bare HTML is 226KB.
        # items[0].id must echo saveItems' id or the endpoint 500s on an undefined lookup.
        _post("/saveSingleFile", {"sessionID": session, "url": url, "title": "Snapshot",
                                  "snapshotContent": "", "items": [{"id": ITEM_KEY}]})


def run(args: list[str], lang: str, dry_run: bool, delay: float = 2.0, snapshot: bool = True) -> int:
    """Import each input. Returns the count that failed."""
    failed = 0
    for i, arg in enumerate(args):
        # ponytail: fixed pace, not a token bucket. Citoid publishes no burst budget, so this
        # is a calibration knob (--delay) rather than a modelled limit -- lower it if it drags.
        if i and delay:
            time.sleep(delay)
        try:
            url, item_lang = normalize(arg, lang)
            item = citation(url, item_lang)
        except (ValueError, urllib.error.HTTPError, urllib.error.URLError, KeyError, IndexError) as e:
            reason = "no citation data (404)" if getattr(e, "code", None) == 404 else e
            print(f"SKIP {arg}: {reason}")
            failed += 1
            continue
        label = f"{item.get('title', '?')}  [{item.get('itemType', '?')}]"
        if dry_run:
            print(f"WOULD SAVE {label}")
            continue
        try:
            save(item, url, snapshot)
        except (urllib.error.URLError, OSError) as e:
            # ponytail: connection refused is the one failure worth its own message --
            # it is the expected mistake (Zotero closed) and the traceback hides the fix.
            if isinstance(getattr(e, "reason", None), ConnectionRefusedError) or isinstance(e, ConnectionRefusedError):
                sys.exit("Nothing listening on 127.0.0.1:23119 — start Zotero and select the "
                         "collection you want these saved to, then re-run.")
            print(f"SKIP {arg}: save failed ({e})")
            failed += 1
            continue
        print(f"SAVED {label}")
    return failed


def self_test():
    assert normalize("Minimalismo", "es")[0] == "https://es.wikipedia.org/wiki/Minimalismo"
    assert normalize("es:Meximalismo", "en") == ("https://es.wikipedia.org/wiki/Meximalismo", "es")
    # Unencoded on purpose -- citation() encodes once. Double-encoding breaks Citoid.
    assert normalize("Scrum (project management)", "en")[0].endswith("wiki/Scrum_(project_management)")
    assert normalize("Pensamiento de diseño", "es")[0].endswith("wiki/Pensamiento_de_diseño")
    assert urllib.parse.quote(normalize("Pensamiento de diseño", "es")[0], safe="").endswith("dise%C3%B1o")
    url = "https://en.wikipedia.org/wiki/Design"
    assert normalize(url, "es") == (url, "en")
    try:
        normalize("https://example.com/wiki/Design", "en")
        raise AssertionError("non-wikipedia URL should be rejected")
    except ValueError:
        pass
    # 'Foo: bar' must not be mistaken for a lang prefix
    assert normalize("El: algo", "en")[1] == "en"

    # Real case: 'Double diamond' is a disambiguation page titled like an article.
    assert is_disambiguation({"title": "Double diamond",
                              "abstractNote": "Double diamond may refer to:\n\nDouble Diamond (album)"})
    assert is_disambiguation({"title": "Posthuman (disambiguation)", "abstractNote": ""})
    assert not is_disambiguation({"title": "Design thinking",
                                  "abstractNote": "Design thinking refers to the set of cognitive..."})

    # Real measured byte counts. Culturally-tied topics are substantially richer in Spanish.
    assert pick(18614, 36588)[0] == "other"    # Luis Barragán, 1.97x
    assert pick(11716, 21621)[0] == "other"    # Ricardo Legorreta, 1.85x
    which, note = pick(20265, 25081)           # Teresa Margolles, 1.24x -- under the threshold
    assert which == "primary" and "comparable" in note  # too close to call from bytes: flag it
    assert pick(43878, 40565)[0] == "primary"  # Design thinking: es parity means en is fuller
    assert pick(28387, 0) == ("primary", "no es article")   # Innovation management
    assert pick(0, 12000)[0] == "other"      # es-only subject, found by the verbatim fallback
    assert pick(0, 0)[0] == "none"           # e.g. Gabriel de la Mora: cite MARCO, not Wikipedia
    # thin must not depend on having a counterpart: SCAMPER is 3.4K with no es article
    assert "thin" in pick(3438, 0)[1] and "no es article" in pick(3438, 0)[1]
    assert "thin" not in pick(82700, 9800)[1]  # Diffusion of innovations, substantial
    # Avanzada Regia: en nominally wins, but the useful signal is that both are stubs
    which, note = pick(6532, 5658)
    assert which == "primary" and "thin" in note

    payload = save_payload({"itemType": "encyclopediaArticle", "title": "Design"}, url, "sid")
    assert set(payload) == {"items", "uri", "sessionID"}
    assert len(payload["items"]) == 1 and payload["uri"] == url and payload["sessionID"] == "sid"
    # id is what saveSingleFile looks up; without it that endpoint 500s
    assert payload["items"][0]["id"] == ITEM_KEY
    assert payload["items"][0]["attachments"][0]["singleFile"] is True
    assert "attachments" not in save_payload({"title": "D"}, url, "sid", snapshot=False)["items"][0]
    print("self-test OK")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("inputs", nargs="*", help="Wikipedia URLs or article titles ('es:Title' to override --lang)")
    ap.add_argument("--lang", default="en", help="wiki language code (default: en)")
    ap.add_argument("--search", metavar="QUERY", help="list articles matching QUERY (needs --list-only)")
    ap.add_argument("--category", metavar="NAME", help="list members of Category:NAME (needs --list-only)")
    ap.add_argument("--limit", type=int, help="max candidates (default: 25 search / 500 category)")
    ap.add_argument("--list-only", action="store_true", help="print candidate titles, import nothing")
    ap.add_argument("--compare", action="store_true", help="compare en/es article size for the given titles, import nothing")
    ap.add_argument("--other-lang", default="es", help="language to compare against (default: es)")
    ap.add_argument("--dry-run", action="store_true", help="fetch citations but do not save to Zotero")
    ap.add_argument("--no-snapshot", action="store_true", help="skip the archived page snapshot (saved by default)")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests, Citoid rate-limits (default: 2.0)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()

    if a.self_test:
        self_test()
        sys.exit(0)

    if a.search or a.category:
        # The load-bearing constraint: raw search/category output is ~70% signal, so it must
        # pass through review before anything reaches the library. See .claude/skills/wiki-topic.
        if not a.list_only:
            sys.exit("--search/--category generate unreviewed candidates; add --list-only, prune "
                     "the list, then pipe it back in:\n"
                     "  py scripts/wikipedia_to_zotero.py --search X --list-only > cand.txt\n"
                     "  py scripts/wikipedia_to_zotero.py < cand.txt")
        mode, query = ("search", a.search) if a.search else ("category", a.category)
        for title in candidates(mode, query, a.lang, a.limit):
            print(title)
        sys.exit(0)

    inputs = a.inputs or [ln for ln in (l.strip() for l in sys.stdin) if ln and not ln.startswith("#")]
    if not inputs:
        sys.exit("Nothing to import: pass URLs/titles as arguments or on stdin.")

    if a.compare:
        rows = compare([i.split(":", 1)[1] if i[2:3] == ":" and i[:2].isalpha() else i for i in inputs],
                       a.lang, a.other_lang)
        print(f"{'title':<42}{a.lang:>9}{a.other_lang:>9}  pick  note")
        for r in rows:
            p = f"{r['primary_bytes'] / 1000:.1f}K" if r["primary_bytes"] else "—"
            o = f"{r['other_bytes'] / 1000:.1f}K" if r["other_bytes"] else "—"
            print(f"{r['title'][:41]:<42}{p:>9}{o:>9}  {r['pick']:<5} {r['note']}")
        flip = [r for r in rows if r["pick"] == a.other_lang]
        if flip:
            print(f"\nUse {a.other_lang} for {len(flip)} of {len(rows)} — swap these lines in your list:")
            for r in flip:
                print(f"  {a.other_lang}:{r['other_title']}")
        if gone := [r["title"] for r in rows if r["pick"] == "—"]:
            print(f"\nOn neither wiki ({len(gone)}): " + ", ".join(gone))
        sys.exit(0)
    failed = run(inputs, a.lang, a.dry_run, a.delay, snapshot=not a.no_snapshot)
    print(f"{len(inputs) - failed}/{len(inputs)} ok" + (f", {failed} skipped" if failed else ""))
    sys.exit(1 if failed else 0)
