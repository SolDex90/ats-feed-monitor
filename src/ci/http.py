"""Polite HTTP client.

Rules enforced here (non-negotiable):
- robots.txt is fetched once per host and obeyed for every request.
- At most 1 request per second per host (configurable lower, never higher).
- Honest User-Agent that names the project and a contact address.
- No logins, no CAPTCHA solving, no browser impersonation, no proxy rotation.
  Pages behind a bot challenge are reported as "blocked" and skipped.
"""
from __future__ import annotations

import asyncio
import os
import time
import urllib.robotparser
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

UA_TOKEN = "ats-feed-monitor"
REPO_URL = "https://github.com/SolDex90/ats-feed-monitor"

CHALLENGE_MARKERS = (
    "cf-chl", "challenge-platform", "captcha", "px-captcha", "_incapsula_resource",
    "attention required!", "please enable js and disable any ad blocker", "datadome",
)
# Markers that mean "challenge page" even on HTTP 200 (a plain recaptcha on a form does not).
STRONG_CHALLENGE_MARKERS = ("cf-chl", "challenge-platform", "px-captcha", "_incapsula_resource",
                            "attention required!", "datadome")


def user_agent() -> str:
    contact = os.environ.get("CONTACT_EMAIL", "").strip()
    extra = f"; {contact}" if contact else ""
    return f"{UA_TOKEN}/0.1 (+{REPO_URL}{extra})"


@dataclass
class Result:
    url: str
    status: int            # HTTP status, or 0 for network error, -1 robots disallow, -2 bot challenge
    text: str = ""
    final_url: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        import json
        return json.loads(self.text)


class PoliteClient:
    def __init__(self, per_host_rps: float = 1.0, timeout: float = 20.0, max_bytes: int = 3_000_000):
        if per_host_rps > 1.0:
            raise ValueError("per_host_rps may not exceed 1")
        self.min_interval = 1.0 / per_host_rps
        self.max_bytes = max_bytes
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self.client = httpx.AsyncClient(
            headers={"User-Agent": user_agent(), "Accept": "*/*"},
            timeout=timeout, follow_redirects=True, http2=False,
        )
        self.requests_made = 0

    async def close(self):
        await self.client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        await self.close()

    def _lock(self, host: str) -> asyncio.Lock:
        return self._locks.setdefault(host, asyncio.Lock())

    async def _paced(self, host: str, coro_factory):
        async with self._lock(host):
            wait = self._last.get(host, 0) + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await coro_factory()
            finally:
                self._last[host] = time.monotonic()
                self.requests_made += 1

    async def robots_ok(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        async with self._robots_locks.setdefault(origin, asyncio.Lock()):
            if origin not in self._robots:
                rp = urllib.robotparser.RobotFileParser()
                try:
                    r = await self._paced(parts.netloc, lambda: self.client.get(origin + "/robots.txt"))
                    # RFC 9309: 4xx ("unavailable") -> crawler may access; 5xx ("unreachable") -> assume
                    # complete disallow. A 429 is treated as unreachable (back off, do not crawl).
                    if r.status_code == 429 or r.status_code >= 500:
                        rp.disallow_all = True
                    elif r.status_code >= 400:
                        rp.allow_all = True
                    else:
                        rp.parse(r.text.splitlines())
                except httpx.HTTPError:
                    rp = None                           # unreachable: decide per request (skip)
                self._robots[origin] = rp
        rp = self._robots[origin]
        if rp is None:
            return False
        return rp.can_fetch(UA_TOKEN, url)

    async def request(self, method: str, url: str, *, json_body=None, check_robots: bool = True) -> Result:
        if check_robots and not await self.robots_ok(url):
            return Result(url, -1, error="robots.txt disallows")
        host = urlsplit(url).netloc

        async def go():
            if method == "POST":
                return await self.client.post(url, json=json_body,
                                              headers={"Accept": "application/json", "Content-Type": "application/json"})
            return await self.client.get(url)

        try:
            r = await self._paced(host, go)
        except httpx.HTTPError as e:
            return Result(url, 0, error=type(e).__name__)
        text = r.text[: self.max_bytes] if r.content else ""
        low = text[:20000].lower()
        if r.status_code in (403, 429, 503) and any(m in low for m in CHALLENGE_MARKERS):
            return Result(url, -2, final_url=str(r.url), error="bot challenge")
        if r.status_code == 200 and len(text) < 20000 and any(m in low for m in STRONG_CHALLENGE_MARKERS):
            return Result(url, -2, final_url=str(r.url), error="bot challenge")
        return Result(url, r.status_code, text=text, final_url=str(r.url))

    async def get(self, url: str, **kw) -> Result:
        return await self.request("GET", url, **kw)

    async def post_json(self, url: str, body, **kw) -> Result:
        return await self.request("POST", url, json_body=body, **kw)
