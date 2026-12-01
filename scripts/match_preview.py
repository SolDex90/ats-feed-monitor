"""How many open sales jobs match the owner's preferences (settings.yaml roles/location/comp).

Title and location rules only: descriptions are not fetched yet, so degree requirements, outside-sales
wording and travel inside the description are NOT checked (reported as such). Distances use official
Census Gazetteer centroids (ZCTA for the center ZIP, places for job cities). Full list -> private repo;
public log -> counts only.
"""
import csv, datetime, io, json, math, os, re, sys, zipfile
import httpx, psycopg, yaml
sys.path.insert(0, "src")
from ci.http import user_agent

data_dir = sys.argv[1]
S = yaml.safe_load(open(os.path.join(data_dir, "settings.yaml")))
R, L, C = S["roles"], S["location"], S["compensation"]
FAMILIES = {
    "enterprise_ae": r"\benterprise\b.*\b(account|sales|ae)\b|\b(named|major|national|global|key) accounts?\b",
    "strategic_ae": r"\bstrategic\b.*\b(account|sales|ae|partner)",
    "partner_alliances": r"\bpartner(ship)?s?\b.*\b(manager|director|lead|development|sales|executive)\b|\balliances?\b|\becosystem\b",
    "channel": r"\bchannel\b.*\b(sales|partner|account|manager|director|executive)\b",
    "sales_leadership": r"\b(vice president|vp|svp|avp|rvp|regional vice president|director|head)\b.*\b(sales|revenue|partnerships|business development)\b|\b(sales|account) director\b",
}
INCLUDE = [t.lower() for t in R["include_title_terms"]]
EXCLUDE = [t.lower() for t in R["exclude_title_terms"]] + ["intern", "internship"]
NON_QUOTA = r"\b(engineer|engineering|operations|ops|enablement|analyst|recruit\w*|coordinator|assistant|marketing|" \
            r"support|success|onboarding|implementation|architect|consultant|deal desk|compensation|strategy & operations)\b"
OUTSIDE = [t.lower() for t in R["outside_sales"]["exclude_terms"]]
GENERAL_AE = r"\baccount executive\b|\bsales executive\b|\bbusiness development (manager|executive)\b"


def gaz(kind):
    for year in (2024, 2023):
        url = f"https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{year}_Gazetteer/{year}_Gaz_{kind}_national.zip"
        r = httpx.get(url, headers={"User-Agent": user_agent()}, timeout=120, follow_redirects=True)
        if r.status_code == 200:
            z = zipfile.ZipFile(io.BytesIO(r.content))
            txt = z.read(z.namelist()[0]).decode("latin-1")
            rows = list(csv.reader(io.StringIO(txt), delimiter="\t"))
            head = [h.strip() for h in rows[0]]
            return [dict(zip(head, [c.strip() for c in row])) for row in rows[1:]], year
    raise SystemExit(f"gazetteer {kind} unavailable")


zctas, zyear = gaz("zcta")
center = next(z for z in zctas if z["GEOID"] == L["center"]["zip"])
clat, clon = float(center["INTPTLAT"]), float(center["INTPTLONG"])
places, pyear = gaz("place")
place_xy = {}
for p in places:
    nm = re.sub(r"\s+(city|town|village|CDP|borough|municipality|city and borough|consolidated government.*|"
                r"metro government.*|unified government.*|urban county)$", "", p["NAME"], flags=re.I).lower()
    place_xy.setdefault((nm, p["USPS"]), (float(p["INTPTLAT"]), float(p["INTPTLONG"])))


def miles(lat, lon):
    p1, p2 = math.radians(clat), math.radians(lat)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon - clon) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(a))


radius, buffer = L["commute_radius_miles"], L["borderline_buffer_miles"]
db = psycopg.connect(os.environ["DATABASE_URL"])
rows = db.execute("""select j.id, c.name, j.title, j.location_raw, j.city, j.state, j.remote_type::text,
                            j.comp_min, j.comp_max, j.comp_currency, j.comp_period, j.apply_url, b.ats
                     from career.jobs j join career.companies c on c.id=j.company_id
                     join career.boards b on b.id=j.board_id
                     where j.status='open' and j.role_family='sales'""").fetchall()
funnel = {"open_sales_jobs": len(rows)}
stage = {"excluded_title_terms": 0, "non_quota_role": 0, "outside_sales_title": 0, "not_target_family": 0,
         "general_ae_not_in_families": 0, "location_out": 0, "location_unknown": 0, "comp_below_floor": 0}
buckets, matches, review = {}, [], []
for (jid, co, title, loc, city, state, rt, cmin, cmax, cur, per, url, ats) in rows:
    t = title.lower()
    if any(x in t for x in EXCLUDE):
        stage["excluded_title_terms"] += 1; continue
    if any(x in t for x in OUTSIDE):
        stage["outside_sales_title"] += 1; continue
    fam = next((f for f, rx in FAMILIES.items() if re.search(rx, t)), None) or \
          ("enterprise_ae" if any(x in t for x in INCLUDE) else None)
    if re.search(NON_QUOTA, t) and not re.search(r"\b(account executive|account director|sales director|vp|vice president|head of sales)\b", t):
        stage["non_quota_role"] += 1; continue
    if not fam:
        if re.search(GENERAL_AE, t):
            stage["general_ae_not_in_families"] += 1
        else:
            stage["not_target_family"] += 1
        continue
    # location
    where, dist = None, None
    if rt == "remote_us":
        where = "remote_us"
    elif rt == "remote_restricted":
        where = "remote_in_florida" if state == "FL" else None
    elif rt in ("onsite", "hybrid") and city and state:
        xy = place_xy.get((city.lower(), state))
        if xy:
            dist = round(miles(*xy), 1)
            where = f"{rt}_within_radius" if dist <= radius else (f"{rt}_borderline" if dist <= radius + buffer else None)
        elif state == "FL":
            where = f"{rt}_florida_city_not_found"
    elif rt == "unknown" and re.fullmatch(r"\s*remote\s*", (loc or ""), re.I):
        where = "remote_country_not_stated"
    elif rt == "unknown":
        stage["location_unknown"] += 1; continue
    if not where:
        stage["location_out"] += 1; continue
    # pay: hide only when disclosed annual pay is below the floor even as an OTE estimate (max x multiplier)
    comp_note = "undisclosed"
    if cmax and (per or "").lower() in ("", "year", "yearly", "annual", "per_year", "1 year") and (cur or "USD").upper() == "USD":
        if float(cmax) * C["base_to_ote_multiplier"] < C["floor_ote"]:
            stage["comp_below_floor"] += 1; continue
        comp_note = "disclosed_at_or_above_floor" if float(cmax) >= C["floor_ote"] else "disclosed_maybe_base_check_ote"
    item = {"job_id": jid, "company": co, "title": title, "location": loc, "where": where, "distance_mi": dist,
            "family": fam, "comp_min": float(cmin) if cmin else None, "comp_max": float(cmax) if cmax else None,
            "comp_period": per, "comp": comp_note, "apply_url": url, "ats": ats}
    (review if where in ("remote_country_not_stated", "onsite_borderline", "hybrid_borderline") or
     where.endswith("city_not_found") else matches).append(item)
    buckets[where] = buckets.get(where, 0) + 1
fam_counts = {}
for m in matches:
    fam_counts[m["family"]] = fam_counts.get(m["family"], 0) + 1
comp_counts = {}
for m in matches:
    comp_counts[m["comp"]] = comp_counts.get(m["comp"], 0) + 1
top_cos = {}
for m in matches:
    top_cos[m["company"]] = top_cos.get(m["company"], 0) + 1
summary = {"funnel": funnel, "removed": stage, "matches": len(matches), "needs_review": len(review),
           "by_location": buckets, "matches_by_family": fam_counts, "matches_by_pay": comp_counts,
           "gazetteer_years": [zyear, pyear]}
print(json.dumps(summary), flush=True)
day = datetime.date.today().isoformat()
os.makedirs(os.path.join(data_dir, "reports"), exist_ok=True)
json.dump({**summary, "top_companies": sorted(top_cos.items(), key=lambda x: -x[1])[:40],
           "not_checked": ["degree requirements", "outside-sales or travel wording in descriptions",
                           "base vs OTE when only one pay range is given"],
           "matches": sorted(matches, key=lambda m: (m["company"], m["title"])), "needs_review": review},
          open(os.path.join(data_dir, "reports", f"match-preview-{day}.json"), "w"), indent=1)
