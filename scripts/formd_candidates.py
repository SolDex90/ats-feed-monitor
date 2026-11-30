"""Private tech companies from SEC Form D data sets (official, free, quarterly).

Keeps: industry group Computers / Telecommunications / Other Technology, not a pooled investment fund,
primary issuer, total amount sold >= MIN_SOLD across the window. Writes candidates (not loaded into the DB)
to the private data repo for the owner's review. Public log: counts only.
"""
import csv, io, json, os, re, sys, time, zipfile
import httpx
sys.path.insert(0, "src")
from ci.discover.edgar import sec_ua
from ci.resolve.verify import norm

data_dir = sys.argv[1]
QUARTERS = [f"{y}q{q}" for y in (2024, 2025, 2026) for q in (1, 2, 3, 4)][3:-1]   # 2024q4 .. 2026q3
MIN_SOLD = float(os.environ.get("MIN_SOLD", 5_000_000))
TECH = {"computers", "telecommunications", "other technology"}
HOSTS = ["https://www.sec.gov/files/structureddata/data/form-d-data-sets/{q}_d.zip",
         "https://www.sec.gov/files/datastandardsinnovation/data/form-d-data-sets/{q}_d.zip"]


def table(z, stem):
    name = next(n for n in z.namelist() if os.path.basename(n).upper().startswith(stem))
    return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8", errors="ignore"), delimiter="\t")


cos, got = {}, []
with httpx.Client(headers={"User-Agent": sec_ua(), "Accept-Encoding": "gzip, deflate"}, timeout=120,
                  follow_redirects=True) as c:
    for q in QUARTERS:
        r = None
        for h in HOSTS:
            r = c.get(h.format(q=q))
            time.sleep(1.0)
            if r.status_code == 200:
                break
        if r is None or r.status_code != 200:
            print(json.dumps({"quarter": q, "http": r.status_code if r else None}), flush=True)
            continue
        got.append(q)
        z = zipfile.ZipFile(io.BytesIO(r.content))
        offer = {}
        for o in table(z, "OFFERING"):
            if (o.get("INDUSTRYGROUPTYPE") or "").strip().lower() not in TECH:
                continue
            if (o.get("ISPOOLEDINVESTMENTFUNDTYPE") or "").strip().lower() in ("true", "y", "yes", "1"):
                continue
            try:
                sold = float(o.get("TOTALAMOUNTSOLD") or 0)
            except ValueError:
                sold = 0
            offer[o["ACCESSIONNUMBER"]] = (o["INDUSTRYGROUPTYPE"].strip(), sold)
        filed = {s["ACCESSIONNUMBER"]: s.get("FILING_DATE") or "" for s in table(z, "FORMDSUBMISSION")
                 if s["ACCESSIONNUMBER"] in offer}
        for i in table(z, "ISSUERS"):
            a = i["ACCESSIONNUMBER"]
            if a not in offer or (i.get("IS_PRIMARYISSUER_FLAG") or "").upper() not in ("YES", "Y", "TRUE", "1"):
                continue
            cik, name = (i.get("CIK") or "").lstrip("0"), (i.get("ENTITYNAME") or "").strip()
            if not cik or not name or re.search(r"\b(fund|spv|series|capital partners|holdings? lp|trust|"
                                                r"portfolio|investors?|co-invest|feeder)\b", name, re.I):
                continue
            ind, sold = offer[a]
            e = cos.setdefault(cik, {"name": name, "cik": cik, "industry_group": ind, "city": i.get("CITY"),
                                     "state": i.get("STATEORCOUNTRY"), "max_round_sold_usd": 0, "filings": 0,
                                     "latest_filing": ""})
            e["max_round_sold_usd"] = max(e["max_round_sold_usd"], sold)
            e["filings"] += 1
            e["latest_filing"] = max(e["latest_filing"], filed.get(a, ""))
            e["name"] = name   # latest name wins

import psycopg
existing = set()
if os.environ.get("DATABASE_URL"):
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        existing = {norm(n) for (n,) in db.execute("select name from career.companies")}
rows = [e for e in cos.values() if e["max_round_sold_usd"] >= MIN_SOLD and norm(e["name"]) not in existing]
rows.sort(key=lambda e: -e["max_round_sold_usd"])
os.makedirs(os.path.join(data_dir, "seeds"), exist_ok=True)
with open(os.path.join(data_dir, "seeds", "formd_candidates.csv"), "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["name", "cik", "industry_group", "city", "state", "max_round_sold_usd",
                                      "filings", "latest_filing"])
    w.writeheader()
    w.writerows(rows)
by_ind = {}
for e in rows:
    by_ind[e["industry_group"]] = by_ind.get(e["industry_group"], 0) + 1
print(json.dumps({"quarters": got, "tech_issuers": len(cos), "candidates_over_min": len(rows),
                  "already_in_db_skipped": sum(1 for e in cos.values() if norm(e["name"]) in existing),
                  "by_industry_group": by_ind,
                  "over_20m": sum(1 for e in rows if e["max_round_sold_usd"] >= 2e7)}), flush=True)
