"""Public-company universe from SEC EDGAR bulk files (two downloads, not one request per company).

- submissions.zip: name, SIC, tickers, exchanges, website, filer category for every filer.
- companyfacts.zip: dei:EntityPublicFloat for size bands.
- Websites: EDGAR's own website field; companies without one get a checked domain guess in the resolver.
  (Wikidata's SPARQL and API endpoints are disallowed by robots.txt, so they are not used.)
SEC fair access: declared User-Agent with contact email, well under 10 requests/second.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import zipfile
from urllib.parse import urlsplit

import httpx
import yaml

from ..http import PoliteClient, user_agent

SUBMISSIONS = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
COMPANYFACTS = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"


def sec_ua() -> str:
    contact = os.environ.get("CONTACT_EMAIL", "").strip()
    return f"ats-feed-monitor {contact}" if contact else user_agent()   # SEC format: "Name contact@domain"


class Refused(RuntimeError):
    pass


async def download(url: str, dest: str, ua: str, attempts: int = 3, wait_s: int = 660) -> int:
    """Stream one bulk file. SEC answers 403 'Request Rate Threshold Exceeded' when a shared
    runner IP is over its limit; SEC lifts that after 10 minutes, so wait 11 and try again."""
    async with PoliteClient() as c:
        if not await c.robots_ok(url):
            raise Refused(f"robots.txt disallows {url}")
    for i in range(attempts):
        async with httpx.AsyncClient(headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"},
                                     timeout=900, follow_redirects=True) as cl:
            async with cl.stream("GET", url) as r:
                if r.status_code in (403, 429):
                    body = (await r.aread())[:4000].decode("utf-8", "ignore")
                    t = re.search(r"<title[^>]*>(.*?)</title>|<h1[^>]*>(.*?)</h1>", body, re.I | re.S)
                    page = " ".join((t.group(1) or t.group(2)).split())[:120] if t else ""
                    print(json.dumps({"sec_status": r.status_code, "sec_page": page,
                                      "waiting_minutes": wait_s // 60 if i < attempts - 1 else 0}), flush=True)
                if r.status_code in (403, 429) and i < attempts - 1:
                    await asyncio.sleep(wait_s)
                    continue
                if r.status_code != 200:
                    raise Refused(f"HTTP {r.status_code} for {url}")
                n = 0
                with open(dest, "wb") as f:
                    async for chunk in r.aiter_bytes(1 << 20):
                        f.write(chunk)
                        n += len(chunk)
        await asyncio.sleep(1.0)
        return n
    raise Refused(f"gave up on {url}")


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    host = urlsplit(url).netloc.lower().split(":")[0]
    host = re.sub(r"^(www\d?|ir|investors?|investor-relations)\.", "", host)
    return host if "." in host else None


def load_config(path: str = "config/sic_codes.yaml"):
    cfg = yaml.safe_load(open(path))
    return {int(k): v for k, v in cfg["codes"].items()}, set(cfg["exchanges"])


def filter_submissions(zip_path: str, codes: dict, exchanges: set) -> list[dict]:
    out = []
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not re.fullmatch(r"CIK\d{10}\.json", name):
                continue
            try:
                d = json.loads(z.read(name))
            except ValueError:
                continue
            try:
                sic = int(d.get("sic") or 0)
            except ValueError:
                continue
            if sic not in codes or d.get("entityType") not in (None, "", "operating"):
                continue
            tickers, exs = d.get("tickers") or [], [e for e in (d.get("exchanges") or []) if e]
            if not tickers or not any(e in exchanges for e in exs):
                continue
            biz = (d.get("addresses") or {}).get("business") or {}
            out.append({
                "cik": str(int(d["cik"])), "name": d.get("name", "").strip(),
                "ticker": tickers[0], "exchange": next(e for e in exs if e in exchanges),
                "sic": str(sic), "sic_description": d.get("sicDescription"),
                "industries": codes[sic], "website": d.get("website") or None,
                "filer_category": d.get("category"),
                "hq_city": biz.get("city"), "hq_state": biz.get("stateOrCountry"),
            })
    return out


def public_floats(zip_path: str, ciks: set[str]) -> dict[str, float]:
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        for cik in ciks:
            nm = f"CIK{int(cik):010d}.json"
            if nm not in names:
                continue
            try:
                facts = json.loads(z.read(nm)).get("facts", {}).get("dei", {})
            except ValueError:
                continue
            vals = (facts.get("EntityPublicFloat") or {}).get("units", {}).get("USD") or []
            vals = [v for v in vals if isinstance(v.get("val"), (int, float))]
            if vals:
                out[cik] = float(max(vals, key=lambda v: v.get("end", ""))["val"])
    return out


def size_band(float_usd: float | None, category: str | None, th: dict) -> str:
    if float_usd:
        if float_usd >= th["large"]:
            return "large"
        if float_usd >= th["mid"]:
            return "mid"
        if float_usd >= th["small"]:
            return "small"
        return "micro"
    return "unknown"


def upsert(db, rows: list[dict], floats: dict, websites: dict, th: dict, must_ciks: set[str]) -> dict:
    cur = db.cursor()
    stats = {"companies": 0, "with_domain": 0}
    for r in rows:
        site = r["website"] or websites.get(r["cik"])
        dom = domain_of(site)
        band = size_band(floats.get(r["cik"]), r["filer_category"], th)
        cur.execute(
            """insert into career.companies (name, domain, cik, ticker, exchange, sic, sic_description, size_band,
                   public_float_usd, industries, hq_city, hq_state, status, source, website, filer_category, must_include)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active','edgar',%s,%s,%s)
               on conflict (cik) where cik is not null do update set
                   name=excluded.name, ticker=excluded.ticker, exchange=excluded.exchange, sic=excluded.sic,
                   sic_description=excluded.sic_description, size_band=excluded.size_band,
                   public_float_usd=excluded.public_float_usd, industries=excluded.industries,
                   website=coalesce(excluded.website, career.companies.website),
                   domain=coalesce(career.companies.domain, excluded.domain),
                   filer_category=excluded.filer_category,
                   must_include=career.companies.must_include or excluded.must_include""",
            (r["name"], None, r["cik"], r["ticker"], r["exchange"], r["sic"], r["sic_description"], band,
             floats.get(r["cik"]), r["industries"], r["hq_city"], r["hq_state"], site, r["filer_category"],
             r["cik"] in must_ciks))
        # domain is unique: set it separately so a clash (e.g. two share classes) never aborts the import
        if dom:
            cur.execute("""update career.companies set domain=%s where cik=%s and domain is null
                           and not exists (select 1 from career.companies x where x.domain=%s)""",
                        (dom, r["cik"], dom))
            stats["with_domain"] += cur.rowcount > 0 or 0
        stats["companies"] += 1
    db.commit()
    cur.execute("select count(*) from career.companies where source='edgar' and domain is not null")
    stats["with_domain_total"] = cur.fetchone()[0]
    return stats
