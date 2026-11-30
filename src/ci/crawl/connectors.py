"""Official public job-board feeds. Each returns (ok, jobs, info): jobs are normalized RawJob dicts.

RawJob: ats_job_id, title, department, location_raw, remote_hint, apply_url, posting_url,
posted_at (ISO or None), comp (dict or None). ok=False means the fetch failed: no lifecycle changes.
"""
from __future__ import annotations

import datetime as dt
from urllib.parse import quote

from ..http import PoliteClient


def _iso_ms(ms):
    try:
        return dt.datetime.fromtimestamp(int(ms) / 1000, tz=dt.timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


async def greenhouse(c: PoliteClient, token: str, region: str = "us"):
    host = "boards-api.greenhouse.io" if region == "us" else "boards-api.eu.greenhouse.io"
    r = await c.get(f"https://{host}/v1/boards/{quote(token)}/jobs")
    if not r.ok:
        return False, [], {"http": r.status, "error": r.error}
    try:
        data = r.json().get("jobs")
    except (ValueError, AttributeError):
        return False, [], {"http": r.status, "error": "not json"}
    if not isinstance(data, list):
        return False, [], {"http": r.status, "error": "unexpected shape"}
    out = []
    for j in data:
        out.append({"ats_job_id": str(j.get("id")), "title": (j.get("title") or "").strip(),
                    "department": None, "location_raw": ((j.get("location") or {}).get("name") or "").strip(),
                    "remote_hint": None, "apply_url": j.get("absolute_url") or "",
                    "posting_url": j.get("absolute_url"),
                    "posted_at": j.get("first_published") or None, "comp": None})
    return True, out, {"http": r.status}


async def lever(c: PoliteClient, token: str, region: str = "us"):
    host = "api.lever.co" if region == "us" else "api.eu.lever.co"
    r = await c.get(f"https://{host}/v0/postings/{quote(token)}?mode=json")
    if not r.ok:
        return False, [], {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, [], {"http": r.status, "error": "not json"}
    if not isinstance(data, list):
        return False, [], {"http": r.status, "error": "unexpected shape"}
    out = []
    for j in data:
        cat = j.get("categories") or {}
        sal = j.get("salaryRange") or None
        comp = None
        if sal and (sal.get("min") or sal.get("max")):
            comp = {"min": sal.get("min"), "max": sal.get("max"), "currency": sal.get("currency"),
                    "period": sal.get("interval"), "source": "structured"}
        out.append({"ats_job_id": str(j.get("id")), "title": (j.get("text") or "").strip(),
                    "department": cat.get("team") or cat.get("department"),
                    "location_raw": (cat.get("location") or "").strip(),
                    "remote_hint": j.get("workplaceType"),
                    "apply_url": j.get("applyUrl") or j.get("hostedUrl") or "",
                    "posting_url": j.get("hostedUrl"), "posted_at": _iso_ms(j.get("createdAt")), "comp": comp})
    return True, out, {"http": r.status}


async def ashby(c: PoliteClient, token: str, region: str = "us"):
    r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{quote(token)}?includeCompensation=true")
    if not r.ok:
        return False, [], {"http": r.status, "error": r.error}
    try:
        data = r.json()
    except ValueError:
        return False, [], {"http": r.status, "error": "not json"}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        return False, [], {"http": r.status, "error": "unexpected shape"}
    out = []
    for j in jobs:
        if j.get("isListed") is False:
            continue
        comp = None
        for comp_part in ((j.get("compensation") or {}).get("summaryComponents") or []):
            if comp_part.get("compensationType") == "Salary" and (comp_part.get("minValue") or comp_part.get("maxValue")):
                comp = {"min": comp_part.get("minValue"), "max": comp_part.get("maxValue"),
                        "currency": comp_part.get("currencyCode"), "period": comp_part.get("interval"),
                        "source": "structured"}
                break
        hint = "remote" if j.get("isRemote") else (j.get("workplaceType") or None)
        out.append({"ats_job_id": str(j.get("id")), "title": (j.get("title") or "").strip(),
                    "department": j.get("department") or j.get("team"),
                    "location_raw": (j.get("location") or "").strip(), "remote_hint": hint,
                    "apply_url": j.get("applyUrl") or j.get("jobUrl") or "", "posting_url": j.get("jobUrl"),
                    "posted_at": j.get("publishedAt"), "comp": comp})
    return True, out, {"http": r.status}


async def workday(c: PoliteClient, token: str, region: str = "us", max_pages: int = 60):
    tenant, wd, site = token.split("|")
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    out, offset, total = [], 0, None
    for _ in range(max_pages):
        r = await c.post_json(url, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": ""})
        if not r.ok:
            return False, [], {"http": r.status, "error": r.error}
        try:
            data = r.json()
        except ValueError:
            return False, [], {"http": r.status, "error": "not json"}
        if total is None:
            total = data.get("total") or 0
        posts = data.get("jobPostings") or []
        for p in posts:
            path = p.get("externalPath") or ""
            jid = (p.get("bulletFields") or [path])[0] or path
            link = f"{base}/{site}{path}" if path else ""
            out.append({"ats_job_id": str(jid), "title": (p.get("title") or "").strip(), "department": None,
                        "location_raw": (p.get("locationsText") or "").strip(), "remote_hint": None,
                        "apply_url": link, "posting_url": link, "posted_at": None,
                        "posted_raw": p.get("postedOn"), "comp": None})
        offset += 20
        if not posts or offset >= total:
            break
    complete = total is not None and len(out) >= total
    return True, out, {"http": 200, "total": total, "complete": complete}


CONNECTORS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workday": workday}
