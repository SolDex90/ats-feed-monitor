"""Detect job-board (ATS) references in a careers page's HTML or final URL."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    ats: str
    token: str
    region: str = "us"


_T = r"([A-Za-z0-9][A-Za-z0-9_.-]{0,80})"

PATTERNS: list[tuple[str, re.Pattern, str]] = [
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/" + _T, re.I), "us"),
    ("greenhouse", re.compile(r"(?:job-)?boards\.greenhouse\.io/embed/job_board(?:/js)?\?for=" + _T, re.I), "us"),
    ("greenhouse", re.compile(r"job-boards\.eu\.greenhouse\.io/" + _T, re.I), "eu"),
    ("greenhouse", re.compile(r"(?<![\w.-])(?:job-)?boards\.greenhouse\.io/" + _T, re.I), "us"),
    ("lever", re.compile(r"jobs\.eu\.lever\.co/" + _T, re.I), "eu"),
    ("lever", re.compile(r"jobs\.lever\.co/" + _T, re.I), "us"),
    ("lever", re.compile(r"api\.lever\.co/v0/postings/" + _T, re.I), "us"),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/" + _T, re.I), "us"),
    ("ashby", re.compile(r"api\.ashbyhq\.com/posting-api/job-board/" + _T, re.I), "us"),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/" + _T, re.I), "us"),
    ("workable", re.compile(r"apply\.workable\.com/" + _T, re.I), "us"),
    ("recruitee", re.compile(r"([a-z0-9-]+)\.recruitee\.com", re.I), "us"),
    ("bamboohr", re.compile(r"([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)", re.I), "us"),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/" + _T, re.I), "us"),
    ("icims", re.compile(r"([a-z0-9-]+)\.icims\.com", re.I), "us"),
    ("eightfold", re.compile(r"([a-z0-9-]+)\.eightfold\.ai", re.I), "us"),
    ("successfactors", re.compile(r"(career[0-9a-z]*\.successfactors\.(?:com|eu)/career\?company=[A-Za-z0-9_]+)", re.I), "us"),
    ("taleo", re.compile(r"([a-z0-9-]+)\.taleo\.net", re.I), "us"),
    ("oracle", re.compile(r"([a-z0-9-]+\.fa\.[a-z0-9-]+\.oraclecloud\.com/hcmUI/CandidateExperience/[a-z-]+/sites/[A-Za-z0-9_]+)", re.I), "us"),
    ("phenom", re.compile(r"(cdn\.phenompeople\.com|phenom-people|phenompeople)", re.I), "us"),
]

WORKDAY = re.compile(
    r"([a-z0-9-]+)\.(wd\d{1,3})\.myworkdayjobs(?:-impl)?\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)

# Path segments that are never board tokens
STOP = {"embed", "v1", "jobs", "job", "api", "careers", "search", "en-us", "en", "js", "static",
        "assets", "job_board", "privacy", "apply", "login", "wday", "favicon.ico", "boards", "postings"}

WORKDAY_STOP_SITES = {"wday", "login", "assets", "favicon.ico"}


def find_hits(*texts: str) -> list[Hit]:
    seen: dict[tuple[str, str], Hit] = {}
    for text in texts:
        if not text:
            continue
        for m in WORKDAY.finditer(text):
            tenant, wd, site = m.group(1).lower(), m.group(2).lower(), m.group(3)
            if site.lower() in WORKDAY_STOP_SITES:
                continue
            tok = f"{tenant}|{wd}|{site}"
            seen.setdefault(("workday", tok.lower()), Hit("workday", tok))
        for ats, rx, region in PATTERNS:
            for m in rx.finditer(text):
                tok = m.group(1).strip("./-_")
                if not tok or tok.lower() in STOP:
                    continue
                if ats in ("greenhouse", "lever", "ashby", "smartrecruiters", "workable", "jobvite"):
                    tok = tok.split("?")[0].split("#")[0]
                if ats == "greenhouse":
                    tok = tok.lower()
                if ats == "icims" and tok.lower() in ("www", "careers", "jobs", "cdn"):
                    continue
                seen.setdefault((ats, tok.lower()), Hit(ats, tok, region))
    return list(seen.values())


CAREER_LINK = re.compile(r"""href\s*=\s*["']([^"'#]{1,400})["']""", re.I)
CAREER_WORDS = ("career", "jobs", "join-us", "joinus", "join_us", "work-with-us", "open-positions",
                "openings", "opportunities")


def career_links(html: str, base_url: str, limit: int = 3) -> list[str]:
    """Same-site or ATS links that look like a careers page, in page order."""
    from urllib.parse import urljoin, urlsplit
    base_host = urlsplit(base_url).netloc.lower().removeprefix("www.")
    out: list[str] = []
    for m in CAREER_LINK.finditer(html or ""):
        href = m.group(1).strip()
        if href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        sp = urlsplit(url)
        if sp.scheme not in ("http", "https"):
            continue
        low = url.lower()
        if not any(w in low for w in CAREER_WORDS):
            continue
        host = sp.netloc.lower().removeprefix("www.")
        if host != base_host and not host.endswith("." + base_host) and not base_host.endswith("." + host):
            continue
        if url not in out:
            out.append(url)
        if len(out) >= limit:
            break
    return out


def slug_candidates(name: str, domain: str | None) -> list[str]:
    """Likely board tokens for a company, most likely first."""
    import unicodedata
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"&", " and ", n)
    n = re.sub(r"[.,']", "", n)
    words = [w for w in re.split(r"[^a-z0-9]+", n) if w]
    suffixes = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "llc", "plc",
                "holdings", "holding", "group", "sa", "nv", "ag", "the", "class", "a", "b", "technologies",
                "technology", "software", "systems", "labs", "ai", "hq", "de", "del"}
    core = [w for w in words if w not in suffixes] or words
    cands: list[str] = []
    if domain:
        stem = domain.lower().removeprefix("www.").split(".")[0]
        cands.append(stem)
    if core:
        cands.append("".join(core))
        cands.append("-".join(core))
        cands.append(core[0])
    if words:
        cands.append("".join(words))
    out = []
    for c in cands:
        if c and len(c) >= 3 and c not in out:
            out.append(c)
    return out[:4]
