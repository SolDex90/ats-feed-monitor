"""READ-ONLY report (writes nothing to the database): top 20 preference matches with posting details,
and how many open sales jobs explicitly advertise $200k+ OTE. Reads each board's public feed once with
descriptions (Greenhouse content=true, Lever, Ashby). Output -> private data repo; public log -> counts only.
"""
import asyncio, datetime, glob, html, json, os, re, sys
sys.path.insert(0, "src")
import psycopg
from urllib.parse import quote
from ci.http import PoliteClient

data_dir = sys.argv[1]
day = datetime.date.today().isoformat()
mp = sorted(glob.glob(os.path.join(data_dir, "reports", "match-preview-*.json")))[-1]
M = json.load(open(mp))
db = psycopg.connect(os.environ["DATABASE_URL"])
sales = db.execute("""select j.id, j.ats_job_id, b.ats, b.token, coalesce(b.region,'us'), c.name, j.title,
                             j.comp_min, j.comp_max
                      from career.jobs j join career.boards b on b.id=j.board_id
                      join career.companies c on c.id=j.company_id
                      where j.status='open' and j.role_family='sales'""").fetchall()
open_ids = {r[0] for r in sales}
boards = sorted({(r[2], r[3], r[4]) for r in sales if r[2] in ("greenhouse", "lever", "ashby")})


def text_of(h):
    h = html.unescape(h or "")
    h = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", h, flags=re.I)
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
                          out[(ats, token, str(j["id"]))] = {"text": text_of(j.get("content")),
                                                             "url": j.get("absolute_url"), "location": (j.get("location") or {}).get("name")}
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
                                                             "comp_summary": comp, "url": j.get("jobUrl"),
                                                             "location": j.get("location"), "remote": j.get("isRemote")}
          except ValueError:
              print(json.dumps({'unparsed_board': ats}), flush=True)
        await asyncio.gather(*(one(*b) for b in boards))
    return out

D = asyncio.run(fetch_all())

AMT = r"\$\s?(\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK])"
def amounts(s):
    vals = []
    for m in re.finditer(AMT, s):
        v = m.group(1).replace(",", "").replace(" ", "")
        vals.append(float(v[:-1]) * 1000 if v[-1] in "kK" else float(v))
    return vals

OTE = re.compile(r"\b(OTE|on[- ]target earnings|on[- ]target compensation|target total (cash|compensation)|total target compensation)\b", re.I)
def ote_max(s):
    best = None
    for m in OTE.finditer(s):
        win = s[max(0, m.start() - 200): m.end() + 200]
        a = [x for x in amounts(win) if 50000 <= x <= 2000000]
        if a:
            best = max(best or 0, max(a))
    return best

def facts(t):
    t2 = t or ""
    deg = "required" if re.search(r"(bachelor'?s|BA/BS|BS/BA|degree)[^.\n]{0,60}\b(required|must)\b|\brequired\b[^.\n]{0,40}(bachelor|degree)", t2, re.I) else \
          ("preferred / or equivalent" if re.search(r"bachelor|degree", t2, re.I) else "not stated")
    tr = re.search(r"(?:travel[^.\n]{0,60}?(\d{1,2})\s?%|(\d{1,2})\s?%[^.\n]{0,30}travel)", t2, re.I)
    travel = f"{tr.group(1) or tr.group(2)}%" if tr else ("mentioned" if re.search(r"\btravel", t2, re.I) else "not stated")
    resp = []
    m = re.search(r"(what you.?ll do|responsibilities|in this role|the role|what you will do|your impact|key responsibilities)[^\n]*\n(.{0,2500})", t2, re.I | re.S)
    block = m.group(2) if m else t2
    for line in block.split("\n"):
        line = line.strip(" -•*\t")
        if 25 <= len(line) <= 260 and not re.search(r"(qualif|require|you have|about you|benefit|equal opportunity)", line, re.I):
            resp.append(line)
        if len(resp) == 4:
            break
    return deg, travel, resp

# 1) $200k+ OTE across all open sales jobs
cnt = {"open_sales_jobs": len(sales), "descriptions_read": 0, "explicit_ote_200k_plus": 0,
       "pay_range_top_200k_plus_not_labeled_ote": 0, "workday_or_other_not_checked": 0}
explicit, ranged = [], []
key_by_id = {}
for (jid, ajid, ats, token, region, co, title, cmin, cmax) in sales:
    d = D.get((ats, token, ajid))
    key_by_id[jid] = (ats, token, ajid)
    if ats not in ("greenhouse", "lever", "ashby"):
        cnt["workday_or_other_not_checked"] += 1; continue
    if not d:
        continue
    cnt["descriptions_read"] += 1
    txt = (d.get("comp_summary") or "") + "\n" + (d.get("text") or "")
    o = ote_max(txt)
    if o and o >= 200000:
        cnt["explicit_ote_200k_plus"] += 1; explicit.append({"company": co, "title": title, "ote_max": o, "url": d.get("url")})
    elif (cmax and float(cmax) >= 200000) or any(x >= 200000 for x in amounts(d.get("comp_summary") or "")):
        cnt["pay_range_top_200k_plus_not_labeled_ote"] += 1; ranged.append({"company": co, "title": title, "max": float(cmax) if cmax else None})
match_ids = {m["job_id"] for m in M["matches"]}
cnt["matches_explicit_ote_200k_plus"] = sum(1 for e in explicit if any(m["company"] == e["company"] and m["title"] == e["title"] for m in M["matches"]))

# 2) top 20: individual-contributor families first, disclosed pay high first, max 2 per company
LEAD = re.compile(r"\b(sales manager|manager, |director, (enterprise |strategic )?sales|sales director|head of|vice president|"
                  r"\bvp\b|rvp|avp|svp|sales leader|team lead|regional director|area director|area sales director)", re.I)
IC_OK = re.compile(r"account director|partner(ships)? manager|channel manager|alliances? manager|partner director|alliance director", re.I)
def rank_group(m):
    t = m["title"]
    if LEAD.search(t) and not IC_OK.search(t):
        return 2                                   # people-management roles last (profile is an individual contributor)
    return 0 if m["family"] in ("enterprise_ae", "strategic_ae") or re.search(r"account (executive|director)", t, re.I) else 1
order = None
def pay_of(m):
    d = D.get(key_by_id.get(m["job_id"], ()), {})
    txt = (d.get("comp_summary") or "") + "\n" + (d.get("text") or "")
    return ote_max(txt), (m["comp_max"] or 0)
cands = [m for m in M["matches"] if m["job_id"] in open_ids]
cands.sort(key=lambda m: (rank_group(m), -(pay_of(m)[0] or pay_of(m)[1] or 0), m["company"]))
top, per = [], {}
for m in cands:
    if per.get(m["company"], 0) >= 2:
        continue
    per[m["company"]] = per.get(m["company"], 0) + 1
    d = D.get(key_by_id.get(m["job_id"], ()), {})
    deg, travel, resp = facts(d.get("text"))
    o, cm = pay_of(m)
    top.append({"company": m["company"], "title": m["title"], "location": d.get("location") or m["location"],
                "where": m["where"], "family": m["family"], "role_type": ["individual contributor (AE)", "individual contributor (partner/channel)", "people manager"][rank_group(m)],
                "pay_listed": d.get("comp_summary") or (f"${m['comp_min']:,.0f} - ${m['comp_max']:,.0f}" if m["comp_max"] else "not disclosed"),
                "ote_in_text": o, "degree": deg, "travel": travel, "responsibilities": resp,
                "apply_url": m["apply_url"], "posting_url": d.get("url")})
    if len(top) == 20:
        break
os.makedirs(os.path.join(data_dir, "reports"), exist_ok=True)
json.dump({"generated": day, "match_file": os.path.basename(mp), "counts": cnt, "top20": top,
           "explicit_ote_200k_plus": sorted(explicit, key=lambda e: -e["ote_max"]), "ranges_200k_plus_not_ote": ranged},
          open(os.path.join(data_dir, "reports", f"top-matches-{day}.json"), "w"), indent=1)
print(json.dumps(cnt), flush=True)
