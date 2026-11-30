"""Load private-company seed lists (names and domains only) from the private data repo."""
from __future__ import annotations

import csv
import os


def load(db, data_dir: str) -> dict:
    cur = db.cursor()
    stats = {"private_rows": 0, "private_added": 0, "already_present": 0, "must_include_marked": 0}
    path = os.path.join(data_dir, "seeds", "private_companies.csv")
    for r in csv.DictReader(open(path, newline="")):
        stats["private_rows"] += 1
        dom = r["domain"].strip().lower().removeprefix("www.")
        inds = [i.strip() for i in r.get("industries", "").split(";") if i.strip()]
        cur.execute("select id from career.companies where domain=%s", (dom,))
        if cur.fetchone():
            stats["already_present"] += 1
            continue
        cur.execute("""insert into career.companies (name, domain, size_band, industries, status, source, website)
                       values (%s, %s, 'private', %s, 'review', %s, %s)""",
                    (r["name"].strip(), dom, inds, "list:" + (r.get("source") or "private").strip(), "https://" + dom))
        stats["private_added"] += 1
    mpath = os.path.join(data_dir, "seeds", "must_include.csv")
    if os.path.exists(mpath):
        for r in csv.DictReader(open(mpath, newline="")):
            cur.execute("""update career.companies set must_include = true
                           where (cik is not null and cik = nullif(%s,'')) or domain = %s""",
                        (r.get("cik", "").strip(), r["domain"].strip().lower()))
            stats["must_include_marked"] += cur.rowcount
    db.commit()
    return stats
