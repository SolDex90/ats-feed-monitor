"""Phase 1 command line: build the company universe and resolve job boards.

python -m ci.universe edgar   <data_dir>     # SEC bulk files (name, SIC, website, size)
python -m ci.universe seeds   <data_dir>     # private lists + must-include
python -m ci.universe resolve <data_dir> [--minutes N] [--retry]
python -m ci.universe report  <data_dir>
Public log output is counts only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile

import psycopg
import yaml


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], keepalives=1, keepalives_idle=30)


def thresholds(conn) -> dict:
    cur = conn.cursor()
    cur.execute("select value->'size_thresholds_usd' from career.settings where id=1")
    row = cur.fetchone()
    return row[0] if row and row[0] else {"large": 1e10, "mid": 2e9, "small": 3e8}


def cmd_edgar(args):
    from .discover import edgar
    codes, exchanges = edgar.load_config()
    must = set()
    mpath = os.path.join(args.data_dir, "seeds", "must_include.csv")
    if os.path.exists(mpath):
        import csv
        must = {r["cik"].strip() for r in csv.DictReader(open(mpath)) if r.get("cik", "").strip()}
    with tempfile.TemporaryDirectory() as tmp:
        sub = os.path.join(tmp, "submissions.zip")
        n = asyncio.run(edgar.download(edgar.SUBMISSIONS, sub, edgar.sec_ua()))
        print(json.dumps({"submissions_zip_mb": round(n / 1e6)}), flush=True)
        rows = edgar.filter_submissions(sub, codes, exchanges)
        os.remove(sub)
        print(json.dumps({"listed_companies_in_target_sic": len(rows)}), flush=True)
        facts = os.path.join(tmp, "companyfacts.zip")
        n = asyncio.run(edgar.download(edgar.COMPANYFACTS, facts, edgar.sec_ua()))
        print(json.dumps({"companyfacts_zip_mb": round(n / 1e6)}), flush=True)
        floats = edgar.public_floats(facts, {r["cik"] for r in rows})
        os.remove(facts)
    sites: dict = {}
    print(json.dumps({"public_float_found": len(floats),
                      "with_edgar_website": sum(1 for r in rows if r["website"])}), flush=True)
    with db() as conn:
        print(json.dumps(edgar.upsert(conn, rows, floats, sites, thresholds(conn), must)), flush=True)


def cmd_seeds(args):
    from .discover import seeds
    with db() as conn:
        print(json.dumps(seeds.load(conn, args.data_dir)), flush=True)


def cmd_resolve(args):
    from .resolve import resolver
    with db() as conn:
        stats = asyncio.run(resolver.run(conn, deadline_s=args.minutes * 60, limit=args.limit,
                                         retry_unresolved=args.retry, reguess=args.reguess))
    print(json.dumps(stats), flush=True)


def cmd_report(args):
    from . import report
    with db() as conn:
        rep = report.build(conn)
    path = report.write(rep, args.data_dir)
    print(json.dumps(report.public_summary(rep), indent=1), flush=True)
    print(f"full report written to the private data repo: {os.path.basename(path)}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["edgar", "seeds", "resolve", "report"])
    p.add_argument("data_dir")
    p.add_argument("--minutes", type=float, default=300)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--retry", action="store_true")
    p.add_argument("--reguess", action="store_true")
    a = p.parse_args()
    {"edgar": cmd_edgar, "seeds": cmd_seeds, "resolve": cmd_resolve, "report": cmd_report}[a.command](a)


if __name__ == "__main__":
    main()
