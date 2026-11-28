"""Phase 0 check: private data repo access + load settings into the DB.

Prints pass/fail lines only. Never prints settings values, secrets or personal data.
Usage: python scripts/phase0_check.py <data_repo_dir>
"""
import io, json, os, sys, zipfile, datetime, urllib.request
import yaml, psycopg

GAZ = [f"https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{y}_Gazetteer/{y}_Gaz_zcta_national.zip" for y in (2024, 2023, 2022)]

def ua():
    contact = os.environ.get("CONTACT_EMAIL", "").strip()
    return f"ats-feed-monitor/0.1 ({contact})" if contact else "ats-feed-monitor/0.1"

def zcta_centroid(zip5):
    for url in GAZ:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua()})
            raw = urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:
            print(f"gazetteer {url.split('/')[-1]}: unavailable ({type(e).__name__})"); continue
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            name = [n for n in z.namelist() if n.endswith(".txt")][0]
            lines = z.read(name).decode("utf-8", "replace").splitlines()
        hdr = [h.strip() for h in lines[0].split("\t")]
        gi, la, lo = hdr.index("GEOID"), hdr.index("INTPTLAT"), hdr.index("INTPTLONG")
        for ln in lines[1:]:
            c = ln.split("\t")
            if c[gi].strip() == zip5:
                return float(c[la]), float(c[lo])
    return None

def main(data_dir):
    ok = True
    s = yaml.safe_load(open(os.path.join(data_dir, "settings.yaml")))
    # basic validation
    checks = {
        "version is int": isinstance(s.get("version"), int),
        "radius 1-200": 1 <= s["location"]["commute_radius_miles"] <= 200,
        "floor <= target": s["compensation"]["floor_ote"] <= s["compensation"]["target_ote"],
        "include_undisclosed true": s["compensation"]["include_undisclosed"] is True,
        "weights sum to 1": abs(sum(s["scoring"]["weights"].values()) - 1) < 1e-6,
        "per_host_rps <= 1": s["crawl"]["per_host_rps"] <= 1,
        "paid scoring off": s["scoring"].get("paid_ai_scoring") is False,
    }
    for k, v in checks.items():
        print(f"settings check '{k}': {'PASS' if v else 'FAIL'}"); ok &= v
    c = s["location"]["center"]
    if c.get("zip") and (c.get("lat") is None or c.get("lon") is None):
        ll = zcta_centroid(c["zip"])
        print(f"center resolved from Census ZCTA centroid: {'PASS' if ll else 'FAIL'}")
        if not ll: return False
        c["lat"], c["lon"] = round(ll[0], 4), round(ll[1], 4)
        # sanity: must be in the Sarasota area
        near = 26.9 < c["lat"] < 27.7 and -82.9 < c["lon"] < -82.0
        print(f"center is in the Sarasota area: {'PASS' if near else 'FAIL'}"); ok &= near
    ver = s["version"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=False) as db:
        cur = db.cursor()
        cur.execute("""insert into career.settings_history (version, value, updated_at, updated_by)
                       values (%s, %s, now(), 'claude-code') on conflict (version) do nothing""", (ver, json.dumps(s)))
        cur.execute("""insert into career.settings (id, version, value, updated_by) values (1, %s, %s, 'claude-code')
                       on conflict (id) do update set version=excluded.version, value=excluded.value,
                       updated_at=now(), updated_by=excluded.updated_by
                       where career.settings.version <= excluded.version""", (ver, json.dumps(s)))
        db.commit()
        cur.execute("select version, (value->'location'->'center'->>'lat') is not null from career.settings where id=1")
        row = cur.fetchone()
        good = row is not None and row[0] == ver and row[1]
        print(f"settings version {ver} stored in DB with center coordinates: {'PASS' if good else 'FAIL'}"); ok &= good
        cur.execute("select count(*) from career.settings_history")
        print(f"settings history rows: {cur.fetchone()[0]}")
    return ok

if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1]) else 1)
