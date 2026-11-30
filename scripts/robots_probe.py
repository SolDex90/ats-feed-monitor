"""Print robots.txt status and the verdict for given URLs (public info only)."""
import asyncio, sys, urllib.robotparser
from urllib.parse import urlsplit
sys.path.insert(0, "src")
import httpx
from ci.http import user_agent, UA_TOKEN
from ci.discover.edgar import sec_ua

async def main(urls):
    for ua_name, ua in (("crawler UA", user_agent()),):
        async with httpx.AsyncClient(headers={"User-Agent": ua}, timeout=30, follow_redirects=True) as c:
            for u in urls:
                p = urlsplit(u); robots = f"{p.scheme}://{p.netloc}/robots.txt"
                try:
                    r = await c.get(robots)
                except httpx.HTTPError as e:
                    print(f"[{ua_name}] {robots} -> error {type(e).__name__}")
                    continue
                rp = urllib.robotparser.RobotFileParser()
                if r.status_code < 400: rp.parse(r.text.splitlines())
                verdict = rp.can_fetch(UA_TOKEN, u) if r.status_code < 400 else f"robots HTTP {r.status_code}"
                print(f"[{ua_name}] {robots} -> HTTP {r.status_code}; allowed({u}) = {verdict}")
                if r.status_code >= 400:
                    import re as _re
                    print("   body: " + _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", r.text))[:400])
                if r.status_code < 400:
                    lines = [l for l in r.text.splitlines() if l.strip()][:40]
                    print("   " + "\n   ".join(lines))
                await asyncio.sleep(1.5)
asyncio.run(main(sys.argv[1:]))
