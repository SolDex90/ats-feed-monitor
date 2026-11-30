import asyncio, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import httpx
from ci.http import PoliteClient

ROBOTS = "User-agent: *\nDisallow: /private\n"

def make_client():
    calls = []
    def handler(req):
        calls.append((time.monotonic(), str(req.url)))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if req.url.path == "/blocked":
            return httpx.Response(403, text="<html>cf-chl challenge</html>")
        return httpx.Response(200, text="ok")
    c = PoliteClient()
    c.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c, calls

def test_robots_disallow_honored():
    async def go():
        c, calls = make_client()
        r = await c.get("https://x.test/private/page")
        await c.close()
        return r, calls
    r, calls = asyncio.run(go())
    assert r.status == -1
    assert all("/private" not in u for _, u in calls)

def test_rate_limit_one_per_second_per_host():
    async def go():
        c, calls = make_client()
        await asyncio.gather(*(c.get(f"https://x.test/p{i}") for i in range(3)))
        await c.close()
        return calls
    calls = asyncio.run(go())
    times = [t for t, u in calls]
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(g >= 0.95 for g in gaps), gaps

def test_bot_challenge_reported():
    async def go():
        c, _ = make_client()
        r = await c.get("https://x.test/blocked")
        await c.close()
        return r
    assert asyncio.run(go()).status == -2

def test_rps_cap():
    import pytest
    with pytest.raises(ValueError):
        PoliteClient(per_host_rps=2)
