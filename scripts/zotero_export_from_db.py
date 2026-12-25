"""Build a Better-BibTeX-shaped JSON export straight from zotero.sqlite.

Stand-in for a manual 'Better BibTeX JSON' export. Uses the citation key that
Zotero stores for each item (field citationKey, the same one the bridge ledger
has); only an item without one gets author+year+first-title-word.

Usage: python scripts/zotero_export_from_db.py
Writes rag_store/bbt-export.json (the path zotero_sync.py reads via rag.toml).
"""
import json
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from pathlib import Path

import rag_utils as U

ZOTERO_DIR = Path(U.load_config()["zotero"]["storage_path"]).parent  # holds zotero.sqlite and storage/
OUT = Path(__file__).resolve().parent.parent / "rag_store" / "bbt-export.json"
STOPWORDS = {"a", "an", "the", "el", "la", "los", "las", "de", "un", "una", ""}


def ascii_word(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def main():
    # ponytail: copy the db so a running Zotero (locked sqlite) can't break the read
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "z.sqlite"
        shutil.copy(ZOTERO_DIR / "zotero.sqlite", db)
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row

        items = {}
        for r in c.execute("""
            select i.itemID, i.key, it.typeName from items i
            join itemTypes it on it.itemTypeID = i.itemTypeID
            where it.typeName not in ('attachment','note','annotation')
              and i.itemID not in (select itemID from deletedItems)
              and i.libraryID = 1"""):
            items[r["itemID"]] = {"itemKey": r["key"], "itemType": r["typeName"],
                                  "creators": [], "attachments": [], "collections": []}

        for r in c.execute("""
            select id.itemID, coalesce(b.fieldName, f.fieldName) fieldName, v.value from itemData id
            join items i on i.itemID = id.itemID
            join fieldsCombined f on f.fieldID = id.fieldID
            join itemDataValues v on v.valueID = id.valueID
            left join baseFieldMappingsCombined m on m.itemTypeID = i.itemTypeID and m.fieldID = id.fieldID
            left join fieldsCombined b on b.fieldID = m.baseFieldID
            where coalesce(b.fieldName, f.fieldName) in
              ('title','date','publisher','publicationTitle','url','citationKey')"""):
            if r["itemID"] in items:
                items[r["itemID"]][r["fieldName"]] = r["value"]

        for r in c.execute("""
            select ic.itemID, ct.creatorType, cr.lastName, cr.firstName from itemCreators ic
            join creators cr on cr.creatorID = ic.creatorID
            join creatorTypes ct on ct.creatorTypeID = ic.creatorTypeID
            order by ic.itemID, ic.orderIndex"""):
            if r["itemID"] in items:
                cr = {"creatorType": r["creatorType"]}
                if r["firstName"]:
                    cr["lastName"], cr["firstName"] = r["lastName"], r["firstName"]
                else:
                    cr["name"] = r["lastName"]
                items[r["itemID"]]["creators"].append(cr)

        for r in c.execute("""
            select ia.parentItemID, ia.path, i.key from itemAttachments ia
            join items i on i.itemID = ia.itemID
            where ia.parentItemID is not null and ia.path is not null"""):
            if r["parentItemID"] in items:
                p = r["path"]
                if p.startswith("storage:"):
                    p = str(ZOTERO_DIR / "storage" / r["key"] / p[len("storage:"):])
                items[r["parentItemID"]]["attachments"].append({"path": p})
        for r in c.execute("""
            select ci.itemID, co.collectionName from collectionItems ci
            join collections co on co.collectionID = ci.collectionID"""):
            if r["itemID"] in items:
                items[r["itemID"]]["collections"].append(r["collectionName"])
        c.close()  # release the file so TemporaryDirectory can delete it on Windows

    out, seen = [], set()
    for it in items.values():
        if it.get("citationKey"):
            seen.add(it["citationKey"])
            out.append(it)
            continue
        author = next((cr.get("lastName") or cr.get("name", "") for cr in it["creators"]), "")
        m = re.search(r"\d{4}", str(it.get("date", "")))
        year = m.group(0) if m else "nd"
        word = next((w for w in re.split(r"\s+", it.get("title", ""))
                     if ascii_word(w) not in STOPWORDS), "")
        key = f"{ascii_word(author) or 'anon'}{year}{ascii_word(word)}"
        while key in seen:  # ponytail: dedupe by suffixing 'x', BBT does the same idea with a,b,c
            key += "x"
        seen.add(key)
        it["citationKey"] = key
        out.append(it)

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"items": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(out)} items -> {OUT}")


if __name__ == "__main__":
    main()
