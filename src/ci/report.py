"""Coverage report for the company universe. Written to the PRIVATE data repo; the public log gets totals only."""
from __future__ import annotations

import datetime
import json
import os


Q = {
    "companies_total": "select count(*) from career.companies where status in ('active','review')",
    "companies_verified": """select count(distinct c.id) from career.companies c join career.boards b on b.company_id=c.id
                             where b.status in ('ok','empty') and c.status in ('active','review')""",
    "boards_verified_with_jobs": "select count(*) from career.boards where status='ok'",
    "boards_verified_empty": "select count(*) from career.boards where status='empty'",
    "open_jobs_on_verified_boards": "select coalesce(sum(last_job_count),0) from career.boards where status='ok'",
}

GROUPED = {
    "by_ats_verified": """select ats, count(*) from career.boards where status in ('ok','empty') group by 1 order by 2 desc""",
    "by_ats_detected_not_yet_supported": """select ats, count(*) from career.boards where status='unverified' group by 1 order by 2 desc""",
    "by_confidence": """select coalesce(confidence,'?'), count(*) from career.boards where status in ('ok','empty') group by 1 order by 2 desc""",
    "by_source": """select split_part(source,':',1), count(*) from career.companies where status in ('active','review') group by 1 order by 2 desc""",
    "resolve_status": """select coalesce(resolve_status,'not_attempted'), count(*) from career.companies
                         where status in ('active','review') group by 1 order by 2 desc""",
    "by_size_band_total": """select size_band::text, count(*) from career.companies where status in ('active','review') group by 1 order by 2 desc""",
    "by_size_band_verified": """select c.size_band::text, count(distinct c.id) from career.companies c join career.boards b on b.company_id=c.id
                                where b.status in ('ok','empty') and c.status in ('active','review') group by 1 order by 2 desc""",
    "by_industry_verified": """select i, count(distinct c.id) from career.companies c join career.boards b on b.company_id=c.id,
                               unnest(c.industries) i where b.status in ('ok','empty') group by 1 order by 2 desc""",
}


def build(db) -> dict:
    cur = db.cursor()
    rep: dict = {"generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    for k, q in Q.items():
        cur.execute(q)
        rep[k] = int(cur.fetchone()[0])
    for k, q in GROUPED.items():
        cur.execute(q)
        rep[k] = {str(a): int(b) for a, b in cur.fetchall()}
    cur.execute("""select c.name, c.must_include, coalesce(string_agg(b.ats || ':' || b.status, ', '), 'none')
                   from career.companies c left join career.boards b on b.company_id=c.id
                   where c.must_include group by c.id, c.name, c.must_include order by c.name""")
    rep["must_include"] = [{"name": n, "boards": b} for n, _, b in cur.fetchall()]
    cur.execute("""select c.name, c.domain, c.size_band::text, c.resolve_status, left(coalesce(c.resolve_notes,''),200)
                   from career.companies c where c.status in ('active','review') and c.size_band in ('large','mid')
                   and not exists (select 1 from career.boards b where b.company_id=c.id and b.status in ('ok','empty'))
                   order by c.public_float_usd desc nulls last limit 150""")
    rep["largest_unresolved"] = [dict(zip(("name", "domain", "size", "status", "notes"), r)) for r in cur.fetchall()]
    cur.execute("select pg_database_size(current_database())/1048576.0")
    rep["db_size_mb"] = round(float(cur.fetchone()[0]), 1)
    return rep


def write(rep: dict, data_dir: str) -> str:
    day = rep["generated_at"][:10]
    os.makedirs(os.path.join(data_dir, "reports"), exist_ok=True)
    path = os.path.join(data_dir, "reports", f"coverage-{day}.json")
    json.dump(rep, open(path, "w"), indent=2)
    return path


def public_summary(rep: dict) -> dict:
    """Totals only: safe for the public workflow log."""
    keys = ("companies_total", "companies_verified", "boards_verified_with_jobs", "boards_verified_empty",
            "open_jobs_on_verified_boards", "by_ats_verified", "by_ats_detected_not_yet_supported",
            "by_confidence", "by_source", "resolve_status", "by_size_band_total", "by_size_band_verified", "db_size_mb")
    return {k: rep[k] for k in keys}
