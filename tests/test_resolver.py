import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import httpx
from ci.http import PoliteClient
from ci.resolve import resolver

def client(routes):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        key = f"{req.url.host}{req.url.path}"
        if key in routes:
            body = routes[key]
            return httpx.Response(200, json=body) if not isinstance(body, str) else httpx.Response(200, text=body)
        return httpx.Response(404, text="nope")
    c = PoliteClient()
    c.min_interval = 0.0
    c.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c

def run(c, co):
    async def go():
        try:
            return await resolver.resolve_company(c, co)
        finally:
            await c.close()
    return asyncio.run(go())

def test_linked_from_site():
    c = client({"acme.com/careers": '<a href="https://boards.greenhouse.io/acmeco">Jobs</a>',
                "boards-api.greenhouse.io/v1/boards/acmeco": {"name": "Acme"},
                "boards-api.greenhouse.io/v1/boards/acmeco/jobs": {"jobs": [{"id": 1}]}})
    r = run(c, {"id": 1, "name": "Acme Inc", "domain": "acme.com"})
    assert r["status"] == "resolved"
    b = r["boards"][0]
    assert (b["ats"], b["token"], b["confidence"], b["status"]) == ("greenhouse", "acmeco", "linked_from_site", "ok")

def test_greenhouse_guess_needs_name_match():
    c = client({"boards-api.greenhouse.io/v1/boards/widget": {"name": "Some Other Co"},
                "boards-api.greenhouse.io/v1/boards/widget/jobs": {"jobs": []}})
    r = run(c, {"id": 2, "name": "Widget", "domain": "widget.io"})
    assert r["status"] == "unresolved"

def test_lever_token_match_on_domain_stem():
    c = client({"api.lever.co/v0/postings/zeta": [{"id": "x"}]})
    r = run(c, {"id": 3, "name": "Zeta Global Holdings", "domain": "zeta.com"})
    assert r["status"] == "resolved" and r["boards"][0]["confidence"] == "token_match"

def test_workday_detect_and_verify():
    c = client({"acme.com/careers": '<a href="https://acme.wd5.myworkdayjobs.com/en-US/External">x</a>',
                "acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs": {"total": 42, "jobPostings": []}})
    r = run(c, {"id": 4, "name": "Acme", "domain": "acme.com"})
    assert r["status"] == "resolved" and r["boards"][0]["ats"] == "workday" and r["boards"][0]["job_count"] == 42

def test_domain_guess_requires_title_match():
    c = client({"zenithdata.com/": "<html><title>Zenith Data | Cloud</title></html>",
                "zenithdata.com/careers": '<a href="https://jobs.lever.co/zenithdata">x</a>',
                "api.lever.co/v0/postings/zenithdata": [{"id": "1"}]})
    r = run(c, {"id": 5, "name": "Zenith Data Inc", "domain": None})
    assert r["domain_guess"] == "zenithdata.com" and r["status"] == "resolved"
    c = client({"zenithdata.com/": "<html><title>Parked domain</title></html>"})
    r = run(c, {"id": 6, "name": "Zenith Data Inc", "domain": None})
    assert r["domain_guess"] is None

def test_smartrecruiters_robots_disallow_recorded():
    def handler(req):
        if req.url.host == "api.smartrecruiters.com" and req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if str(req.url) == "https://acme.com/careers":
            return httpx.Response(200, text='<a href="https://careers.smartrecruiters.com/Acme1">x</a>')
        return httpx.Response(404)
    c = PoliteClient(); c.min_interval = 0.0
    c.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    r = run(c, {"id": 7, "name": "Acme", "domain": "acme.com"})
    assert any(b["ats"] == "smartrecruiters" and b["status"] == "robots_disallow" for b in r["boards"])

def test_hint_is_verified_before_saving():
    resolver.HINTS.clear()
    resolver.HINTS["bigco"] = [("lever", "bigco-real", "us"), ("lever", "bigco-bad", "us")]
    c = client({"api.lever.co/v0/postings/bigco-real": [{"id": 1}]})
    r = run(c, {"id": 3, "name": "BigCo Inc", "domain": None})
    resolver.HINTS.clear()
    assert r["status"] == "resolved"
    assert r["boards"][0]["confidence"] == "known_token" and r["boards"][0]["token"] == "bigco-real"

def test_guess_domain_uses_core_name():
    c = client({"ciscosystems.com/": "x", "cisco.com/": "<title>Cisco - Networking</title>"})
    async def go():
        try:
            return await resolver.guess_domain(c, "CISCO SYSTEMS, INC.")
        finally:
            await c.close()
    assert asyncio.run(go()) == "cisco.com"

def test_new_hiring_systems_verify():
    from ci.resolve import verify
    c = client({"apply.workable.com/api/v1/widget/accounts/acme": {"name": "Acme", "jobs": [{"shortcode": "AB1", "title": "AE", "url": "https://apply.workable.com/acme/j/AB1"}]},
                "acme.recruitee.com/api/offers/": {"offers": []},
                "acme.bamboohr.com/careers/list": {"result": [{"id": 7, "jobOpeningName": "AE"}]}})
    async def go():
        try:
            return [await verify.VERIFIERS[a](c, "acme") for a in ("workable", "recruitee", "bamboohr")]
        finally:
            await c.close()
    res = asyncio.run(go())
    assert [r[0] for r in res] == [True, True, True]
    assert [r[1]["job_count"] for r in res] == [1, 0, 1]
