"""Builds the Command Center dashboard files (data/cc/) from the newest workspace snapshot.
Read-only toward the database and the job boards. Each file stays under 180 KB so it fits one artifact document.
The scheduled Claude task copies data/cc/* into the Command Center (jobsync/*)."""
import glob, gzip, html, json, os, sys

data_dir = sys.argv[1]
snaps = sorted(glob.glob(os.path.join(data_dir, "reports", "workspace-snapshot-*.json*")),
               key=lambda p: (os.path.basename(p).split(".")[0], p.endswith(".gz")))  # same day: prefer the newer .gz output
src = snaps[-1]
d = json.load(gzip.open(src, "rt") if src.endswith(".gz") else open(src))


def clean(o):
    if isinstance(o, str):
        return html.unescape(o).replace("\xa0", " ")
    if isinstance(o, list):
        return [clean(x) for x in o]
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    return o


d = clean(d)
B = d["built_at"]
rp = os.path.join(data_dir, "cc_roadmap.json")
roadmap = json.load(open(rp)) if os.path.exists(rp) else []
out = os.path.join(data_dir, "cc")
os.makedirs(out, exist_ok=True)
for f in glob.glob(os.path.join(out, "*.json")):
    os.remove(f)
core = {k: d[k] for k in ("built_at", "generated", "totals", "runs", "funnel", "coverage", "counts")}
core["roadmap"] = roadmap
core["source"] = "Read-only snapshot from the private career-intel-data repo (" + os.path.basename(src) + ")"
json.dump(core, open(os.path.join(out, "core.json"), "w"))
json.dump({"built_at": B, "companies": d["companies"]}, open(os.path.join(out, "companies.json"), "w"))
parts, cur, sz = [], [], 0
for j in d["jobs"]:
    s = len(json.dumps(j))
    if sz + s > 170000 and cur:
        parts.append(cur); cur, sz = [], 0
    cur.append(j); sz += s
if cur:
    parts.append(cur)
for i, p in enumerate(parts, 1):
    json.dump({"built_at": B, "part": i, "of": len(parts), "jobs": p}, open(os.path.join(out, f"jobs{i}.json"), "w"))
last = d["runs"][-1] if d["runs"] else {}
man = {"built_at": B, "snapshot_date": d["generated"], "job_parts": len(parts), "jobs": len(d["jobs"]),
       "companies": len(d["companies"]), "crawl_run_id": last.get("id"), "crawl_run_started": last.get("started"),
       "files": ["core.json", "companies.json"] + [f"jobs{i}.json" for i in range(1, len(parts) + 1)]}
json.dump(man, open(os.path.join(out, "manifest.json"), "w"), indent=1)
print(json.dumps({k: man[k] for k in ("snapshot_date", "job_parts", "jobs", "companies", "crawl_run_id")}))
