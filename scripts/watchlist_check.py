"""Check each manual-watchlist careers URL (one polite GET, robots.txt obeyed) and record status + date."""
import asyncio, csv, datetime, os, sys
sys.path.insert(0, "src")
from ci.http import PoliteClient

path = os.path.join(sys.argv[1], "watchlist", "manual_career_pages.csv")
rows = list(csv.DictReader(open(path)))

async def main():
    async with PoliteClient() as c:
        for r in rows:
            res = await c.get(r["careers_url"])
            r["last_http"] = {-1: "robots_disallow", -2: "bot_challenge", 0: "network_error"}.get(res.status, res.status)
            r["last_checked"] = datetime.date.today().isoformat()
asyncio.run(main())
with open(path, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
ok = sum(1 for r in rows if str(r["last_http"]).startswith(("2", "3")))
print({"watchlist_links": len(rows), "ok": ok}, flush=True)
