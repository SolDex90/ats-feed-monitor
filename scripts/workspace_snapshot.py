"""READ-ONLY snapshot for the Command Center workspace (writes nothing to the database).

Collects: collection runs and reliability, coverage totals, every preference match with pay details
(posted range, OTE found in the text, commission wording), a short job description and the direct
application link, plus per-company hiring numbers measured from our own collection.
Reads each matched board's public feed once (Greenhouse content=true, Lever, Ashby).
Output -> private data repo reports/workspace-snapshot-DATE.json; public log -> counts only.
"""
import asyncio, datetime, glob, html, json, os, re, sys
sys.path.insert(0, "src")
import psycopg
from urllib.parse import quote
from ci.http import PoliteClient

data_dir = sys.argv[1]
now = datetime.datetime.now(datetime.timezone.utc)
day = now.date().isoformat()
mp = sorted(glob.glob(os.path.join(data_dir, "reports", "match-preview-*.json")))[-1]
M = json.load(open(mp))
cov_path = sorted(glob.glob(os.path.join(data_dir, "reports", "coverage-*.json")))[-1]
COV = json.load(open(cov_path))
db = psycopg.connect(os.environ["DATABASE_URL"])
db.execute("set transaction read only")


def q(sql, *a):
    return db.execute(sql, a).fetchall()


# ---------- collection runs and totals ----------
runs = [dict(zip(["id", "kind", "started", "finished", "attempted", "ok", "failed", "robots", "suspicious", "seen", "new",
                  "changed", "closed", "open_total", "duration_s", "db_mb", "notes"], r)) for r in q(
    """select id, kind, started_at, finished_at, boards_attempted, boards_ok, boards_failed, boards_skipped_robots,
              boards_suspicious, jobs_seen, jobs_new, jobs_changed, jobs_closed, open_jobs_total, duration_s, db_size_mb, notes
       from career.crawl_runs order by id""")]
for r in runs:
    for k in ("started", "finished"):
        r[k] = r[k].isoformat() if r[k] else None
    r["db_mb"] = float(r["db_mb"]) if r["db_mb"] is not None else None
tot = dict(zip(["companies", "verified_companies", "boards_ok", "open_jobs", "open_sales"], q(
    """select (select count(*) from career.companies),
              (select count(distinct company_id) from career.boards where status in ('ok','empty')),
              (select count(*) from career.boards where status in ('ok','empty')),
              (select count(*) from career.jobs where status='open'),
              (select count(*) from career.jobs where status='open' and role_family='sales')""")[0]))
tot["jobs_ever_seen"] = q("select count(*) from career.jobs")[0][0]
tot["db_mb"] = round(q("select pg_database_size(current_database())")[0][0] / 1048576, 1)

# ---------- companies (our own measurements) ----------
co_rows = q("""
  with b as (select company_id, string_agg(distinct ats, ', ') ats from career.boards where status in ('ok','empty') group by company_id),
       o as (select company_id, count(*) filter (where status='open') open_jobs,
                    count(*) filter (where status='open' and role_family='sales') sales_jobs,
                    count(*) filter (where role_family='sales' and first_seen_at > now() - interval '7 days') sales_new_7d,
                    count(*) filter (where role_family='sales' and closed_at > now() - interval '7 days') sales_closed_7d,
                    count(*) filter (where role_family='sales' and repost_of is not null) sales_reposts
             from career.jobs group by company_id),
       s as (select company_id, count(*) days from career.company_daily_stats group by company_id)
  select c.id, c.name, c.source, c.ticker, c.size_band::text, c.industries, c.hq_state, b.ats,
         coalesce(o.open_jobs,0), coalesce(o.sales_jobs,0), coalesce(o.sales_new_7d,0), coalesce(o.sales_closed_7d,0),
         coalesce(o.sales_reposts,0), coalesce(s.days,0)
  from career.companies c join b on b.company_id=c.id left join o on o.company_id=c.id left join s on s.company_id=c.id""")
match_by_co = {}
for m in M["matches"]:
    match_by_co[m["company"]] = match_by_co.get(m["company"], 0) + 1
companies = []
for (cid, name, src, ticker, size, inds, st, ats, oj, sj, n7, c7, rp, days) in co_rows:
    companies.append({"name": name, "listed": "public" if src == "edgar" else "private" if src == "list" else src,
                      "ticker": ticker, "size": size, "industry": (inds or [None])[0], "hq_state": st, "ats": ats,
                      "open_jobs": oj, "sales_jobs": sj, "sales_new_7d": n7, "sales_closed_7d": c7,
                      "sales_reposts": rp, "matches": match_by_co.get(name, 0), "days_tracked": days})
companies.sort(key=lambda c: (-c["matches"], -c["sales_jobs"], c["name"]))

# ---------- matched jobs: details from the public feeds ----------
ids = [m["job_id"] for m in M["matches"] + M.get("needs_review", [])]
J = {r[0]: r for r in q("""select j.id, j.ats_job_id, b.ats, b.token, coalesce(b.region,'us'), j.status,
                                  j.first_seen_at, j.posted_at, j.comp_min, j.comp_max, j.department
                           from career.jobs j join career.boards b on b.id=j.board_id where j.id = any(%s)""", ids)}
boards = sorted({(r[2], r[3], r[4]) for r in J.values() if r[2] in ("greenhouse", "lever", "ashby")})


def text_of(h):
    h = html.unescape(h or "")
    h = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", h, flags=re.I)
    h = re.sub(r"<li[^>]*>", "\n- ", h, flags=re.I)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", "", h)).strip()


async def fetch_all():
    out = {}
    async with PoliteClient(max_bytes=60_000_000) as c:
        async def one(ats, token, region):
            try:
                if ats == "greenhouse":
                    host = "boards-api.greenhouse.io" if region == "us" else "boards-api.eu.greenhouse.io"
                    r = await c.get(f"https://{host}/v1/boards/{quote(token)}/jobs?content=true")
                    if r.ok:
                        for j in r.json().get("jobs", []):
                            out[(ats, token, str(j["id"]))] = {"text": text_of(j.get("content")), "url": j.get("absolute_url"),
                                                               "location": (j.get("location") or {}).get("name")}
                elif ats == "lever":
                    host = "api.lever.co" if region == "us" else "api.eu.lever.co"
                    r = await c.get(f"https://{host}/v0/postings/{quote(token)}?mode=json")
                    if r.ok:
                        for j in r.json():
                            parts = [j.get("descriptionPlain") or ""] + \
                                    [f"{l.get('text')}:\n{text_of(l.get('content'))}" for l in (j.get("lists") or [])] + \
                                    [j.get("additionalPlain") or ""]
                            out[(ats, token, str(j["id"]))] = {"text": "\n".join(parts), "url": j.get("hostedUrl"),
                                                               "location": (j.get("categories") or {}).get("location")}
                else:
                    r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{quote(token)}?includeCompensation=true")
                    if r.ok:
                        for j in r.json().get("jobs", []):
                            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
                            out[(ats, token, str(j["id"]))] = {"text": (j.get("descriptionPlain") or text_of(j.get("descriptionHtml"))),
                                                               "comp_summary": comp, "url": j.get("jobUrl"), "location": j.get("location")}
            except ValueError:
                print(json.dumps({"unparsed_board": ats}), flush=True)
        await asyncio.gather(*(one(*b) for b in boards))
    return out


D = asyncio.run(fetch_all())

AMT = r"\$\s?(\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK])"


def amounts(s):
    vals = []
    for m in re.finditer(AMT, s or ""):
        v = m.group(1).replace(",", "").replace(" ", "")
        vals.append(float(v[:-1]) * 1000 if v[-1] in "kK" else float(v))
    return vals


OTE = re.compile(r"\b(OTE|on[- ]target earnings|on[- ]target compensation|target total (cash|compensation)|total target compensation)\b", re.I)
BASE = re.compile(r"\bbase (salary|pay|compensation|range)\b|\bannual base\b|\bbase\b(?= of| range| between| is)", re.I)
COMM = re.compile(r"\b(commission\w*|variable (pay|compensation|comp)|uncapped|accelerators?|\d{2}\s?/\s?\d{2} (split|pay mix|mix)|"
                  r"pay mix|incentive (compensation|plan)|bonus)\b", re.I)


def near(rx, s, a, b, w=160):
    return bool(rx.search(s[max(0, a - w): b + w]))


def pay_details(txt, cmin, cmax):
    """What the posting says about pay. Every figure is quoted from the employer's posting or feed."""
    s = txt or ""
    ote = None
    for m in OTE.finditer(s):
        win = s[max(0, m.start() - 200): m.end() + 200]
        a = [x for x in amounts(win) if 50000 <= x <= 2000000]
        if a:
            ote = max(ote or 0, max(a))
    base = None
    for m in re.finditer(AMT, s):
        if near(BASE, s, m.start(), m.end()) and not near(OTE, s, m.start(), m.end(), 60):
            seg = s[max(0, m.start() - 10): m.end() + 40]
            a = [x for x in amounts(seg) if 40000 <= x <= 1500000]
            if a:
                base = [min(a), max(a)] if len(a) > 1 else [a[0], a[0]]
                break
    comm = []
    for m in COMM.finditer(s):
        a = s.rfind("\n", 0, m.start()) + 1
        b = s.find("\n", m.end())
        line = s[a: b if b > 0 else len(s)].strip(" -•*\t")
        if 15 <= len(line) and line not in comm:
            comm.append(line[:260])
        if len(comm) == 2:
            break
    rng = None
    if cmax:
        rng = [float(cmin) if cmin else None, float(cmax)]
    return {"ote": ote, "base": base, "commission": comm, "posted_range": rng}


def describe(t):
    t = t or ""
    def block(rx, n, skip):
        m = re.search(rx, t, re.I | re.S)
        out = []
        if not m:
            return out
        for line in m.group(2).split("\n"):
            line = line.strip(" -•*\t")
            if 25 <= len(line) <= 280 and not re.search(skip, line, re.I):
                out.append(line)
            if len(out) == n:
                break
        return out
    resp = block(r"(what you.?ll do|responsibilities|in this role|the role|what you will do|your impact|key responsibilities|the opportunity)[^\n]*\n(.{0,3000})",
                 6, r"(qualif|require|you have|about you|benefit|equal opportunity|salary|compensation)")
    req = block(r"(what you.?ll bring|requirements|qualifications|about you|you have|what we.?re looking for|who you are)[^\n]*\n(.{0,3000})",
                5, r"(benefit|equal opportunity|salary|compensation|we offer)")
    first = re.sub(r"\s+", " ", t)[:420]
    deg = "required" if re.search(r"(bachelor'?s|BA/BS|BS/BA|degree)[^.\n]{0,60}\b(required|must)\b|\brequired\b[^.\n]{0,40}(bachelor|degree)", t, re.I) else \
          ("preferred or equivalent" if re.search(r"bachelor|degree", t, re.I) else "not stated")
    tr = re.search(r"(?:travel[^.\n]{0,60}?(\d{1,2})\s?%|(\d{1,2})\s?%[^.\n]{0,30}travel)", t, re.I)
    travel = f"{tr.group(1) or tr.group(2)}%" if tr else ("mentioned" if re.search(r"\btravel", t, re.I) else "not stated")
    return {"intro": first, "responsibilities": resp, "requirements": req, "degree": deg, "travel": travel}


LEAD = re.compile(r"\b(sales manager|manager, |director, (enterprise |strategic )?sales|sales director|head of|vice president|"
                  r"\bvp\b|rvp|avp|svp|sales leader|team lead|regional director|area director|area sales director)", re.I)
IC_OK = re.compile(r"account director|partner(ships)? manager|channel manager|alliances? manager|partner director|alliance director", re.I)
FAM = {"enterprise_ae": "Enterprise AE", "strategic_ae": "Strategic AE", "partner_alliances": "Partner / alliances",
       "channel": "Channel sales", "sales_leadership": "Sales leadership"}
WHERE = {"remote_us": "Remote, US", "remote_in_florida": "Remote, Florida", "remote_country_not_stated": "Remote, country not stated",
         "onsite_local": "On site near you", "hybrid_local": "Hybrid near you"}


def role_type(m):
    if LEAD.search(m["title"]) and not IC_OK.search(m["title"]):
        return "people manager"
    return "individual contributor"


jobs, cnt = [], {"matches": len(M["matches"]), "needs_review": len(M.get("needs_review", [])), "described": 0,
                 "closed_since_match": 0, "ote_found": 0, "base_found": 0, "commission_found": 0}
for review, lst in ((False, M["matches"]), (True, M.get("needs_review", []))):
    for m in lst:
        r = J.get(m["job_id"])
        if not r:
            continue
        _, ajid, ats, token, region, status, first, posted, cmin, cmax, dept = r
        if status != "open":
            cnt["closed_since_match"] += 1
            continue
        d = D.get((ats, token, ajid), {})
        txt = (d.get("comp_summary") or "") + "\n" + (d.get("text") or "")
        if d:
            cnt["described"] += 1
        pay = pay_details(txt, cmin, cmax)
        cnt["ote_found"] += bool(pay["ote"]); cnt["base_found"] += bool(pay["base"]); cnt["commission_found"] += bool(pay["commission"])
        why = [f"{FAM.get(m['family'], m['family'])}: one of your target role types",
               WHERE.get(m["where"], m["where"]) + (f" ({m['distance_mi']:.0f} mi)" if m.get("distance_mi") else "")]
        if m["comp"] == "undisclosed":
            why.append("Pay not posted (kept, as you asked)")
        elif m["comp"].startswith("disclosed_at_or_above"):
            why.append("Posted pay meets your floor")
        elif "check" in m["comp"]:
            why.append("Posted pay may be base only: check OTE")
        jobs.append({"id": m["job_id"], "company": m["company"], "title": m["title"],
                     "location": d.get("location") or m["location"], "where": WHERE.get(m["where"], m["where"]),
                     "family": FAM.get(m["family"], m["family"]), "role_type": role_type(m), "review": review,
                     "dept": dept, "ats": ats, "first_seen": first.date().isoformat() if first else None,
                     "posted": posted.date().isoformat() if posted else None,
                     "pay_summary": d.get("comp_summary") or None, **pay, **(describe(d.get("text")) if d else {}),
                     "why": why, "apply_url": m["apply_url"], "posting_url": d.get("url") or m["apply_url"]})


def rank(j):
    g = 2 if j["role_type"] == "people manager" else (0 if j["family"] in ("Enterprise AE", "Strategic AE") else 1)
    return (j["review"], g, -((j["ote"] or 0) or ((j["posted_range"] or [0, 0])[1] or 0)), j["company"])


jobs.sort(key=rank)
for i, j in enumerate(jobs):
    j["rank"] = i + 1

out = {"built_at": now.isoformat(), "generated": day, "match_file": os.path.basename(mp), "coverage_file": os.path.basename(cov_path),
       "totals": tot, "runs": runs, "funnel": {"open_sales_jobs": M["funnel"]["open_sales_jobs"], "removed": M["removed"],
       "matches_by_family": M.get("matches_by_family"), "matches_by_pay": M.get("matches_by_pay"), "by_location": M.get("by_location")},
       "coverage": {k: COV.get(k) for k in ("companies_total", "companies_verified", "by_ats_verified", "by_ats_detected_not_yet_supported",
                                            "by_size_band_verified", "by_industry_verified", "by_source")},
       "counts": cnt, "companies": companies, "jobs": jobs}
os.makedirs(os.path.join(data_dir, "reports"), exist_ok=True)
import gzip  # dated, compressed copy kept permanently in the private repo; cc_parts.py builds the dashboard files from it
with gzip.open(os.path.join(data_dir, "reports", f"workspace-snapshot-{day}.json.gz"), "wt") as fh:
    json.dump(out, fh, default=str)
print(json.dumps({"jobs": len(jobs), "companies": len(companies), "runs": len(runs), **cnt}), flush=True)
