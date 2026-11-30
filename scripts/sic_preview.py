"""Preview candidate SIC codes: how many listed companies each would add, and the largest by public float.
Writes the full list to the private data repo; the public log shows counts only."""
import asyncio, json, os, sys, tempfile
sys.path.insert(0, "src")
import yaml
from ci.discover import edgar

data_dir = sys.argv[1]
cands = {int(k): v for k, v in yaml.safe_load(open("config/sic_candidates.yaml"))["codes"].items()}
_, exchanges = edgar.load_config()
with tempfile.TemporaryDirectory() as tmp:
    sub = os.path.join(tmp, "s.zip")
    asyncio.run(edgar.download(edgar.SUBMISSIONS, sub, edgar.sec_ua()))
    rows = edgar.filter_submissions(sub, cands, exchanges)
    os.remove(sub)
    facts = os.path.join(tmp, "f.zip")
    asyncio.run(edgar.download(edgar.COMPANYFACTS, facts, edgar.sec_ua()))
    floats = edgar.public_floats(facts, {r["cik"] for r in rows})
th = {"large": 1e10, "mid": 2e9, "small": 3e8}
out = {}
for code in sorted(cands):
    rs = [r for r in rows if int(r["sic"]) == code]
    bands = {}
    for r in rs:
        b = edgar.size_band(floats.get(r["cik"]), None, th)
        bands[b] = bands.get(b, 0) + 1
    top = sorted(rs, key=lambda r: -(floats.get(r["cik"]) or 0))[:12]
    out[code] = {"description": rs[0]["sic_description"] if rs else None, "companies": len(rs), "by_size": bands,
                 "largest": [{"name": r["name"], "ticker": r["ticker"],
                              "public_float_usd_bn": round((floats.get(r["cik"]) or 0) / 1e9, 1)} for r in top]}
    print(json.dumps({"sic": code, "companies": len(rs), "by_size": bands}), flush=True)
os.makedirs(os.path.join(data_dir, "reports"), exist_ok=True)
json.dump(out, open(os.path.join(data_dir, "reports", "sic-candidates.json"), "w"), indent=1)
