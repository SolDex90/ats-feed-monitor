"""Spot-check data accuracy: 10 random boards (DB open count vs a fresh fetch of the same official feed)
and 10 random apply links (must answer 2xx/3xx and not be a 404/410). Prints counts and pass/fail only."""
import asyncio, os, random, sys
sys.path.insert(0, "src")
import psycopg
from ci.http import PoliteClient
from ci.crawl.connectors import CONNECTORS


async def main():
    db = psycopg.connect(os.environ["DATABASE_URL"])
    cur = db.cursor()
    cur.execute("""select b.id, b.ats, b.token, coalesce(b.region,'us'),
                          (select count(*) from career.jobs j where j.board_id=b.id and j.status='open')
                   from career.boards b where b.status='ok' and b.ats = any(%s)
                   order by random() limit 10""", (list(CONNECTORS),))
    boards = cur.fetchall()
    cur.execute("""select j.apply_url, b.ats from career.jobs j join career.boards b on b.id=j.board_id
                   where j.status='open' order by random() limit 10""")
    links = cur.fetchall()
    within, out = 0, []
    async with PoliteClient() as c:
        for bid, ats, token, region, db_open in boards:
            ok, jobs, info = await CONNECTORS[ats](c, token, region)
            live = len({j["ats_job_id"] for j in jobs}) if ok else None
            diff = None if live is None else (abs(live - db_open) / max(live, 1))
            good = diff is not None and (diff <= 0.02 or abs(live - db_open) <= 1)
            within += good
            out.append(f"board {bid} {ats}: db_open={db_open} live={live} {'OK' if good else 'MISMATCH'}")
        link_ok = 0
        for url, ats in links:
            r = await c.get(url)
            good = 200 <= r.status < 400
            link_ok += good
            out.append(f"link ({ats}): HTTP {r.status} {'OK' if good else 'FAIL' if r.status not in (-1, -2) else 'SKIPPED (robots/challenge)'}")
    print("\n".join(out))
    print(f"SUMMARY boards_within_2pct={within}/{len(boards)} links_ok={link_ok}/{len(links)}")

asyncio.run(main())
