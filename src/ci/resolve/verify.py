"""Verify a detected or guessed board through the ATS's public job-board API.

A board is verified when its official public endpoint answers with valid JSON.
Each function returns (verified: bool, info: dict). info has job_count and,
where the API gives it, board_name.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from ..http import PoliteClient


def norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"\b(inc|corp|corporation|co|ltd|llc|plc|holdings|group|technologies|technology|careers|jobs)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def norm_words(s: str) -> str:
    """Lowercase name with legal suffixes removed, words kept."""
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[.,']", "", s)
    return re.sub(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|plc|holdings?|group|the|class [ab])\b", " ", s)


def names_match(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    return na == nb or (min(len(na), len(nb)) >= 4 and (na.startswith(nb) or nb.startswith(na)))


async def greenhouse(c: PoliteClient, token: str, region: str = "us", expect_name: str | None = None):
    """expect_name: for guessed tokens, stop before the jobs call when the board name doesn't match."""
    host = "boards-api.greenhouse.io" if region == "us" else "boards-api.eu.greenhouse.io"
    r = await c.get(f"https://{host}/v1/boards/{quote(token)}")
    if not r.ok:
        return False, {"http": r.status, "error": r.error}
    try:
        name = r.json().get("name") or ""
    except ValueError:
        return False, {"http": r.status, "error": "not json"}
    if expect_name is not None and not names_match(name, expect_name):
        return False, {"http": r.status, "board_name": name, "error": "name mismatch"}
    j = await c.get(f"https://{host}/v1/boards/{quote(token)}/jobs")
    count = None
    if j.ok:
        try:
            count = len(j.json().get("jobs", []))
        except ValueError:
            pass
    return True, {"board_name": name, "job_count": count}


async def lever(c: PoliteClient, token: str, region: str = "us"):
    host = "api.lever.co" if region == "us" else "api.eu.lever.co"
    r = await c.get(f"https://{host}/v0/postings/{quote(token)}?mode=json")
    if not r.ok:
        return False, {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, {"http": r.status, "error": "not json"}
    if not isinstance(data, list):
        return False, {"http": r.status, "error": "unexpected shape"}
    return True, {"job_count": len(data)}


async def ashby(c: PoliteClient, token: str, region: str = "us"):
    r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{quote(token)}")
    if not r.ok:
        return False, {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, {"http": r.status, "error": "not json"}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if jobs is None:
        return False, {"http": r.status, "error": "unexpected shape"}
    return True, {"job_count": len(jobs)}


async def smartrecruiters(c: PoliteClient, token: str, region: str = "us"):
    r = await c.get(f"https://api.smartrecruiters.com/v1/companies/{quote(token)}/postings?limit=1")
    if not r.ok:
        return False, {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, {"http": r.status, "error": "not json"}
    if "totalFound" not in data:
        return False, {"http": r.status, "error": "unexpected shape"}
    return True, {"job_count": data.get("totalFound")}


async def workday(c: PoliteClient, token: str, region: str = "us"):
    tenant, wd, site = token.split("|")
    url = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    r = await c.post_json(url, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    if not r.ok:
        return False, {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, {"http": r.status, "error": "not json"}
    if "total" not in data:
        return False, {"http": r.status, "error": "unexpected shape"}
    return True, {"job_count": data.get("total")}


def _from_connector(name):
    async def v(c: PoliteClient, token: str, region: str = "us"):
        from ..crawl import connectors
        ok, jobs, info = await getattr(connectors, name)(c, token, region)
        if not ok:
            return False, info
        return True, {"job_count": len(jobs), **({"board_name": info["board_name"]} if info.get("board_name") else {})}
    return v


workable = _from_connector("workable")
recruitee = _from_connector("recruitee")
bamboohr = _from_connector("bamboohr")


VERIFIERS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
    "workday": workday,
    "workable": workable,
    "recruitee": recruitee,
    "bamboohr": bamboohr,
}
