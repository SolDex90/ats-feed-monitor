"""Turn a RawJob into DB fields. Only facts present in the feed; nothing is guessed except where marked."""
from __future__ import annotations

import hashlib
import re

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"}
STATE_BY_NAME = {v.lower(): k for k, v in US_STATES.items()}
SALES = re.compile(r"\b(account (executive|director|manager)|sales|business development|partner(ship)?s? manager|"
                   r"alliances?|channel|revenue|ae\b|rvp|regional vice president|customer success manager)", re.I)


def norm_text(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())).strip()


def parse_location(raw: str, hint: str | None):
    """-> city, state, country, remote_type."""
    low = (raw or "").lower()
    h = (hint or "").lower()
    city = state = country = None
    m = re.search(r"([A-Za-z .'-]+),\s*([A-Z]{2})\b", raw or "")
    if m and m.group(2) in US_STATES:
        city = re.sub(r"^.*\b(remote|hybrid|on-?site)\b\s*[-:/,]?\s*", "", m.group(1), flags=re.I).strip()
        city, state, country = (city or None), m.group(2), "US"
    else:
        for name, code in STATE_BY_NAME.items():
            if re.search(rf"\b{name}\b", low):
                state, country = code, "US"
                break
    if not country and re.search(r"\b(united states|usa|u\.s\.|\bus\b)", low):
        country = "US"
    remote = "remote" in low or h == "remote"
    hybrid = "hybrid" in low or h == "hybrid"
    us_words = re.search(r"\b(us|usa|u\.s\.?|united states|north america|americas)\b", low)
    if remote and not hybrid:
        if us_words and not (city or (state and not us_words)):
            rt = "remote_us"
        elif state or city:
            rt = "remote_restricted"          # remote, but tied to a named US place
        elif low.replace("remote", "").strip(" -,/()") == "":
            rt = "unknown"                    # bare "Remote": country not stated, so not assumed
        else:
            rt = "remote_non_us"
    elif hybrid:
        rt = "hybrid"
    elif h in ("onsite", "on-site", "in-office") or city or state:
        rt = "onsite"
    else:
        rt = "unknown"
    return city, state, country, rt


def comp_fields(comp: dict | None):
    if not comp:
        return {"comp_min": None, "comp_max": None, "comp_currency": None, "comp_period": None, "comp_source": None}
    return {"comp_min": comp.get("min"), "comp_max": comp.get("max"), "comp_currency": comp.get("currency"),
            "comp_period": (comp.get("period") or None), "comp_source": comp.get("source")}


def to_row(raw: dict, company_name: str) -> dict:
    city, state, country, rt = parse_location(raw.get("location_raw") or "", raw.get("remote_hint"))
    title = raw["title"] or "(untitled)"
    row = {
        "ats_job_id": raw["ats_job_id"], "title": title, "title_norm": norm_text(title),
        "department": raw.get("department"), "location_raw": raw.get("location_raw") or None,
        "city": city, "state": state, "country": country, "remote_type": rt,
        "apply_url": raw.get("apply_url") or raw.get("posting_url") or "",
        "posting_url": raw.get("posting_url"), "posted_at": raw.get("posted_at"), "posted_raw": raw.get("posted_raw"),
        "role_family": "sales" if SALES.search(title) else None,
        **comp_fields(raw.get("comp")),
    }
    row["fingerprint"] = "|".join([norm_text(company_name), row["title_norm"], norm_text(row["location_raw"])])
    h = "|".join(str(row[k]) for k in ("title", "department", "location_raw", "apply_url", "comp_min", "comp_max",
                                         "comp_currency", "comp_period"))
    row["content_hash"] = hashlib.sha1(h.encode()).hexdigest()
    return row
