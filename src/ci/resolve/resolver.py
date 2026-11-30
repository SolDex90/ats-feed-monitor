"""Find and verify each company's job board.

Order per company:
 1. Careers pages on the company's own site (robots.txt obeyed): /careers, careers.<domain>,
    /jobs, jobs.<domain>, then careers links found on the homepage. ATS links found there
    are verified through the ATS's official public API (confidence 'linked_from_site').
 2. If nothing verified: guess board tokens against the Greenhouse, Lever and Ashby public
    APIs. Greenhouse guesses must return a board whose name matches the company
    ('name_match'); Lever/Ashby guesses must equal the domain stem or the full company
    slug ('token_match'). A 404 means no board.
Results are written per company, so the run can stop at a deadline and resume later.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

import psycopg

from ..http import PoliteClient
from . import verify
from .patterns import career_links, find_hits, slug_candidates

VERIFIABLE = set(verify.VERIFIERS)


async def _fetch_careers(c: PoliteClient, domain: str):
    """Return (texts, careers_url, blocked) from the company's own site."""
    d = domain.lower().removeprefix("www.")
    texts: list[str] = []
    careers_url = None
    blocked = False
    tried: set[str] = set()

    async def grab(url):
        nonlocal careers_url, blocked
        if url in tried:
            return None
        tried.add(url)
        r = await c.get(url)
        if r.status == -2:
            blocked = True
            return None
        if r.ok:
            texts.extend([r.final_url, r.text])
            careers_url = careers_url or r.final_url
            return r
        return None

    for url in (f"https://{d}/careers", f"https://careers.{d}", f"https://{d}/jobs", f"https://jobs.{d}"):
        await grab(url)
        if find_hits(*texts):
            return texts, careers_url, blocked
    home = await c.get(f"https://{d}/") if f"https://{d}/" not in tried else None
    if home is not None:
        if home.status == -2:
            blocked = True
        elif home.ok:
            texts.extend([home.final_url])
            for link in career_links(home.text, home.final_url, limit=2):
                r = await grab(link)
                if r is not None:
                    for sub in career_links(r.text, r.final_url, limit=1):
                        await grab(sub)
                if find_hits(*texts):
                    break
            texts.append(home.text)   # footer links on the homepage itself
    return texts, careers_url, blocked


TITLE = re.compile(r"<title[^>]*>(.*?)</title>|property=[\"']og:site_name[\"']\s+content=[\"']([^\"']+)", re.I | re.S)


def _core_words(name: str) -> list[str]:
    cands = slug_candidates(name, None)
    hyph = next((x for x in cands if "-" in x), None)
    return hyph.split("-") if hyph else ([cands[0]] if cands else [])


async def guess_domain(c: PoliteClient, name: str) -> str | None:
    """Try <core>.com, <core-with-hyphens>.com, <first word>.com (and .ai only for names with 'AI').
    Accept only if the homepage title or og:site_name contains the company's core name."""
    core = _core_words(name)
    if not core:
        return None
    joined = "".join(core)
    first = core[0]
    tries = [f"{joined}.com"]
    if len(core) > 1:
        tries += [f"{'-'.join(core)}.com", f"{first}.com"]
    if re.search(r"\bai\b", name.lower()):
        tries.append(f"{joined}.ai")
    # the title must contain the joined core name, or the first word when it is distinctive (5+ letters)
    needs = [joined] + ([first] if len(core) > 1 and len(first) >= 5 else [])
    if len(joined) < 3:
        return None
    for d in dict.fromkeys(tries):
        r = await c.get(f"https://{d}/")
        if not r.ok:
            continue
        titles = re.sub(r"[^a-z0-9]", "", " ".join(a or b for a, b in TITLE.findall(r.text[:200000])).lower())
        if any(n in titles for n in needs):
            return d
    return None


def load_hints(path: str = "config/board_hints.csv") -> dict[str, list[tuple[str, str, str]]]:
    """Known board tokens for large companies whose careers pages are script-rendered.
    Every hint is still verified through the ATS's public API before it is saved."""
    import csv
    import os as _os
    out: dict[str, list[tuple[str, str, str]]] = {}
    if not _os.path.exists(path):
        return out
    for r in csv.DictReader(open(path)):
        out.setdefault(verify.norm(r["company"]), []).append((r["ats"], r["token"], r.get("region") or "us"))
    return out


HINTS: dict = {}


async def resolve_company(c: PoliteClient, co: dict) -> dict:
    """co: {id, name, domain}. Returns {status, notes, boards:[...], careers_url, domain_guess}."""
    boards: list[dict] = []
    notes: list[str] = []
    careers_url = None
    blocked = False
    domain_guess = None
    if not co.get("domain"):
        domain_guess = await guess_domain(c, co["name"])
        if domain_guess:
            co = {**co, "domain": domain_guess}
            notes.append("website found by checked guess")
    if co.get("domain"):
        texts, careers_url, blocked = await _fetch_careers(c, co["domain"])
        hits = find_hits(*texts)
        for h in hits[:6]:
            if h.ats in VERIFIABLE:
                ok, info = await verify.VERIFIERS[h.ats](c, h.token, h.region)
                if ok:
                    boards.append({"ats": h.ats, "token": h.token, "region": h.region,
                                   "status": "ok" if (info.get("job_count") or 0) > 0 else "empty",
                                   "confidence": "linked_from_site", **info})
                elif info.get("http") == -1:
                    boards.append({"ats": h.ats, "token": h.token, "region": h.region,
                                   "status": "robots_disallow", "confidence": "linked_from_site"})
                else:
                    notes.append(f"{h.ats}:{h.token} failed verify ({info.get('http')})")
            else:
                boards.append({"ats": h.ats, "token": h.token, "region": h.region,
                               "status": "unverified", "confidence": "linked_from_site"})
        if blocked:
            notes.append("careers site behind a bot challenge (skipped)")
    else:
        notes.append("no website on file")

    for ats, token, region in HINTS.get(verify.norm(co["name"]), []):
        if any(b["status"] in ("ok", "empty") for b in boards):
            break
        ok, info = await verify.VERIFIERS[ats](c, token, region)
        if ok:
            boards.append({"ats": ats, "token": token, "region": region,
                           "status": "ok" if (info.get("job_count") or 0) > 0 else "empty",
                           "confidence": "known_token", **info})
        else:
            notes.append(f"hint {ats} failed verify ({info.get('http')})")

    if not any(b["status"] in ("ok", "empty") for b in boards):
        cands = slug_candidates(co["name"], co.get("domain"))
        stem = co["domain"].lower().removeprefix("www.").split(".")[0] if co.get("domain") else None
        strong = [t for t in cands if t == stem or (len(t) >= 5 and t == cands[1 if stem else 0])]
        for t in cands[:2]:
            ok, info = await verify.greenhouse(c, t, expect_name=co["name"])
            if ok:
                boards.append({"ats": "greenhouse", "token": t, "region": "us",
                               "status": "ok" if (info.get("job_count") or 0) > 0 else "empty",
                               "confidence": "name_match", **info})
                break
        if not any(b["status"] in ("ok", "empty") for b in boards):
            for ats in ("lever", "ashby"):
                for t in strong:
                    ok, info = await verify.VERIFIERS[ats](c, t)
                    if ok and (info.get("job_count") or 0) > 0:
                        boards.append({"ats": ats, "token": t, "region": "us", "status": "ok",
                                       "confidence": "token_match", **info})
                        break
                if any(b["status"] == "ok" for b in boards):
                    break

    verified = any(b["status"] in ("ok", "empty") for b in boards)
    status = ("resolved" if verified else "blocked" if blocked else
              "no_site" if not co.get("domain") and not boards else "unresolved")
    return {"status": status, "notes": "; ".join(notes)[:900], "boards": boards, "careers_url": careers_url,
            "domain_guess": domain_guess}


def save(db, co: dict, res: dict):
    cur = db.cursor()
    for b in res["boards"]:
        cur.execute(
            """insert into career.boards (company_id, ats, token, region, status, board_name, confidence,
                   verified_at, careers_url, last_job_count, discovered_via, robots_ok)
               values (%s,%s,%s,%s,%s,%s,%s, case when %s in ('ok','empty') then now() end, %s, %s, 'resolver', true)
               on conflict (ats, token) do update set
                   status = excluded.status, board_name = coalesce(excluded.board_name, career.boards.board_name),
                   verified_at = coalesce(excluded.verified_at, career.boards.verified_at),
                   last_job_count = coalesce(excluded.last_job_count, career.boards.last_job_count),
                   careers_url = coalesce(excluded.careers_url, career.boards.careers_url)
               where career.boards.company_id = excluded.company_id""",
            (co["id"], b["ats"], b["token"], b.get("region"), b["status"], b.get("board_name"),
             b.get("confidence"), b["status"], res.get("careers_url"), b.get("job_count")))
    if res.get("domain_guess"):
        cur.execute("""update career.companies set domain=%s, website=coalesce(website, 'https://' || %s)
                       where id=%s and domain is null and not exists (select 1 from career.companies x where x.domain=%s)""",
                    (res["domain_guess"], res["domain_guess"], co["id"], res["domain_guess"]))
    cur.execute("""update career.companies set resolve_status=%s, resolve_attempted_at=now(), resolve_notes=%s
                   where id=%s""", (res["status"], res["notes"], co["id"]))
    db.commit()


async def run(db, *, deadline_s: float, limit: int | None = None, retry_unresolved: bool = False,
              concurrency: int = 48, reguess: bool = False) -> dict:
    HINTS.update(load_hints())
    cur = db.cursor()
    if reguess:   # forget unverified guessed websites so the improved guesser runs again
        cur.execute("""update career.companies set domain=null
                       where resolve_notes like '%%checked guess%%' and resolve_status <> 'resolved'""")
        db.commit()
    where = "resolve_attempted_at is null" + (" or resolve_status in ('unresolved','blocked','no_site')" if retry_unresolved else "")
    cur.execute(f"""select id, name, domain from career.companies
                    where status in ('active','review') and ({where})
                    order by must_include desc, (size_band in ('large','mid')) desc, id
                    {'limit %d' % limit if limit else ''}""")
    todo = [{"id": r[0], "name": r[1], "domain": r[2]} for r in cur.fetchall()]
    stop_at = time.monotonic() + deadline_s
    stats = {"queued": len(todo), "done": 0, "resolved": 0, "stopped_early": False}
    sem = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()

    conn = {"db": db}

    def save_retry(co, res):
        """Neon can drop a long-lived connection; reconnect once and retry."""
        try:
            save(conn["db"], co, res)
        except psycopg.OperationalError:
            try:
                conn["db"].close()
            except Exception:
                pass
            conn["db"] = psycopg.connect(os.environ["DATABASE_URL"], keepalives=1, keepalives_idle=30)
            stats["reconnects"] = stats.get("reconnects", 0) + 1
            save(conn["db"], co, res)

    async with PoliteClient() as c:
        async def one(co):
            async with sem:
                if time.monotonic() > stop_at:
                    stats["stopped_early"] = True
                    return
                try:
                    res = await resolve_company(c, co)
                except Exception as e:  # never let one company stop the run
                    res = {"status": "unresolved", "notes": f"error {type(e).__name__}", "boards": [], "careers_url": None}
                async with lock:
                    await asyncio.to_thread(save_retry, co, res)
                    stats["done"] += 1
                    stats["resolved"] += res["status"] == "resolved"
                    if stats["done"] % 100 == 0:
                        print(json.dumps({"progress": stats["done"], "resolved": stats["resolved"],
                                          "requests": c.requests_made}), flush=True)

        await asyncio.gather(*(one(co) for co in todo))
        stats["requests"] = c.requests_made
    return stats
