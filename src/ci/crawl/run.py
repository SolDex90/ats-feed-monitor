"""Daily collection from verified job feeds.

python -m ci.crawl.run <data_dir> [--limit N]

Per board (only when the fetch succeeded and the job count is not a suspicious drop):
new -> insert (+ 'reposted' if the same company/title/location closed within 60 days, else 'new');
seen -> last_seen_at, missed_runs=0, 'changed' when content changed; closed and seen again -> 'reopened';
open and missing -> missed_runs+1, closed after settings.crawl.close_after_missed_runs runs (a same-day re-run
does not count as a missed run). A failed fetch or suspicious drop changes no jobs; 3 failures in a row mark the
board broken. Public log output is counts only; the digest goes to the private data repo.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import time

import psycopg
import yaml
from psycopg.types.json import Jsonb

from ..http import PoliteClient
from .connectors import CONNECTORS
from .normalize import to_row

FIELDS = ["title", "title_norm", "department", "location_raw", "city", "state", "country", "remote_type",
          "apply_url", "posting_url", "posted_at", "posted_raw", "role_family", "comp_min", "comp_max",
          "comp_currency", "comp_period", "comp_source", "content_hash", "fingerprint"]


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], keepalives=1, keepalives_idle=30)


def load_settings(data_dir: str) -> dict:
    s = yaml.safe_load(open(os.path.join(data_dir, "settings.yaml")))
    c = s.get("crawl") or {}
    return {"close_after": int(c.get("close_after_missed_runs", 2)),
            "drop_ratio": float(c.get("suspicious_drop_ratio", 0.8))}


def process_board(db, b: dict, ok: bool, raws: list, info: dict, cfg: dict, run_id: int, st: dict):
    cur = db.cursor()
    if not ok:
        robots = info.get("http") == -1   # robots.txt said no (or answered 429/5xx): back off, retry tomorrow
        if robots:
            cur.execute("update career.boards set last_crawled_at=now(), last_http_status=-1 where id=%s", (b["id"],))
        else:
            cur.execute("""update career.boards set last_crawled_at=now(), last_http_status=%s,
                             consecutive_failures=consecutive_failures+1,
                             status = case when consecutive_failures+1 >= 3 then 'broken'::career.board_status else status end
                           where id=%s""", (info.get("http"), b["id"]))
        cur.execute("insert into career.crawl_errors (run_id, board_id, http_status, error) values (%s,%s,%s,%s)",
                    (run_id, b["id"], info.get("http"), (info.get("error") or "")[:300]))
        db.commit()
        st["boards_skipped_robots" if robots else "boards_failed"] += 1
        return
    rows, seen_ids = [], set()
    for r in raws:
        if not r.get("ats_job_id") or r["ats_job_id"] in seen_ids:
            continue
        seen_ids.add(r["ats_job_id"])
        row = to_row(r, b["company_name"])
        if row["apply_url"]:
            rows.append(row)
    cur.execute("select id, ats_job_id, content_hash, status from career.jobs where board_id=%s", (b["id"],))
    existing = {r[1]: r for r in cur.fetchall()}
    prev_open = sum(1 for r in existing.values() if r[3] == "open")
    if prev_open >= 10 and len(rows) < prev_open * (1 - cfg["drop_ratio"]):
        cur.execute("""update career.boards set last_crawled_at=now(), consecutive_failures=consecutive_failures+1,
                         status = case when consecutive_failures+1 >= 3 then 'broken'::career.board_status else status end
                       where id=%s""", (b["id"],))
        cur.execute("insert into career.crawl_errors (run_id, board_id, http_status, error) values (%s,%s,%s,%s)",
                    (run_id, b["id"], 200, f"suspicious drop {prev_open}->{len(rows)}"))
        db.commit()
        st["boards_suspicious"] += 1
        return
    cur.execute("""select fingerprint, max(id) from career.jobs where company_id=%s and status='closed'
                   and closed_at > now() - interval '60 days' group by 1""", (b["company_id"],))
    recently_closed = dict(cur.fetchall())

    new_rows, events = [], []
    for row in rows:
        ex = existing.get(row["ats_job_id"])
        if ex is None:
            new_rows.append(row)
            continue
        jid, _, old_hash, status = ex
        if status == "closed":
            cur.execute(f"""update career.jobs set {", ".join(f"{f}=%s" for f in FIELDS)}, status='open', closed_at=null,
                             close_reason=null, missed_runs=0, last_seen_at=now() where id=%s""",
                        [row[f] for f in FIELDS] + [jid])
            events.append((jid, "reopened", None))
            st["jobs_reopened"] += 1
        elif old_hash != row["content_hash"]:
            cur.execute(f"""update career.jobs set {", ".join(f"{f}=%s" for f in FIELDS)}, missed_runs=0,
                             last_seen_at=now() where id=%s""", [row[f] for f in FIELDS] + [jid])
            events.append((jid, "changed", Jsonb({"content_hash": [old_hash, row["content_hash"]]})))
            st["jobs_changed"] += 1
    seen_existing = [existing[r["ats_job_id"]][0] for r in rows if r["ats_job_id"] in existing]
    if seen_existing:
        cur.execute("update career.jobs set last_seen_at=now(), missed_runs=0 where id = any(%s) and status='open'",
                    (seen_existing,))
    if new_rows:
        cols = ["company_id", "board_id", "ats_job_id"] + FIELDS + ["repost_of"]
        params = [[b["company_id"], b["id"], r["ats_job_id"]] + [r[f] for f in FIELDS] +
                  [recently_closed.get(r["fingerprint"])] for r in new_rows]
        cur.executemany(f"""insert into career.jobs ({", ".join(cols)}) values ({", ".join(["%s"] * len(cols))})
                            on conflict (board_id, ats_job_id) do nothing returning id, repost_of""",
                        params, returning=True)
        while True:
            res = cur.fetchone()
            if res:
                events.append((res[0], "reposted" if res[1] else "new", None))
                st["jobs_new"] += 1
            if not cur.nextset():
                break
    # missing open jobs: count a missed run unless this board already succeeded in the last 12 hours
    complete = info.get("complete", True)
    rerun = b["last_success_at"] is not None and b["last_success_at"] > dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=12)
    missing = [r[0] for k, r in existing.items() if r[3] == "open" and k not in seen_ids]
    if missing and complete and not rerun:
        cur.execute("""update career.jobs set missed_runs = missed_runs + 1 where id = any(%s)""", (missing,))
        cur.execute("""update career.jobs set status='closed', closed_at=now(), close_reason=%s
                       where id = any(%s) and missed_runs >= %s returning id""",
                    (f"missing_{cfg['close_after']}_runs", missing, cfg["close_after"]))
        closed = [r[0] for r in cur.fetchall()]
        events += [(j, "closed", None) for j in closed]
        st["jobs_closed"] += len(closed)
    if events:
        cur.executemany("insert into career.job_events (job_id, kind, changes) values (%s, %s, %s)", events)
    cur.execute("""update career.boards set last_crawled_at=now(), last_success_at=now(), last_http_status=%s,
                     consecutive_failures=0, last_job_count=%s,
                     status = case when %s > 0 then 'ok'::career.board_status else 'empty'::career.board_status end
                   where id=%s""", (info.get("http"), len(rows), len(rows), b["id"]))
    db.commit()
    st["boards_ok"] += 1
    st["jobs_seen"] += len(rows)


async def crawl(db, data_dir: str, limit: int | None = None, concurrency: int = 32) -> dict:
    cfg = load_settings(data_dir)
    cur = db.cursor()
    cur.execute("insert into career.crawl_runs (kind) values ('crawl') returning id")
    run_id = cur.fetchone()[0]
    db.commit()
    cur.execute(f"""select b.id, b.company_id, b.ats, b.token, coalesce(b.region,'us'), b.last_success_at, c.name
                    from career.boards b join career.companies c on c.id=b.company_id
                    where (b.status in ('ok','empty') or (b.status='broken' and b.last_http_status=-1))
                      and b.ats = any(%s) and c.status in ('active','review')
                    order by b.id {'limit %d' % limit if limit else ''}""", (list(CONNECTORS),))
    boards = [dict(zip(("id", "company_id", "ats", "token", "region", "last_success_at", "company_name"), r))
              for r in cur.fetchall()]
    st = {k: 0 for k in ("boards_ok", "boards_failed", "boards_skipped_robots", "boards_suspicious", "jobs_seen",
                         "jobs_new", "jobs_changed", "jobs_closed", "jobs_reopened")}
    st["boards_attempted"] = len(boards)
    t0 = time.monotonic()
    sem, lock = asyncio.Semaphore(concurrency), asyncio.Lock()
    conn = {"db": db}

    def save(b, ok, raws, info):
        try:
            process_board(conn["db"], b, ok, raws, info, cfg, run_id, st)
        except psycopg.OperationalError:
            try:
                conn["db"].close()
            except Exception:
                pass
            conn["db"] = connect()
            process_board(conn["db"], b, ok, raws, info, cfg, run_id, st)

    async with PoliteClient() as c:
        async def one(b):
            async with sem:
                try:
                    ok, raws, info = await CONNECTORS[b["ats"]](c, b["token"], b["region"])
                except Exception as e:   # one board never stops the run
                    ok, raws, info = False, [], {"http": 0, "error": type(e).__name__}
            async with lock:
                await asyncio.to_thread(save, b, ok, raws, info)
        await asyncio.gather(*(one(b) for b in boards))
        st["requests"] = c.requests_made
    db = conn["db"]
    cur = db.cursor()
    cur.execute("""insert into career.company_daily_stats (company_id, day, open_jobs, open_sales_jobs, new_jobs,
                       closed_jobs, open_candidates)
                   select j.company_id, current_date, count(*) filter (where j.status='open'),
                          count(*) filter (where j.status='open' and j.role_family='sales'),
                          count(*) filter (where e.kinds && array['new','reposted']::career.event_kind[]),
                          count(*) filter (where e.kinds && array['closed']::career.event_kind[]),
                          count(*) filter (where j.status='open' and j.is_candidate)
                   from career.jobs j
                   left join lateral (select array_agg(kind) kinds from career.job_events x
                                      where x.job_id=j.id and x.at >= current_date) e on true
                   group by j.company_id
                   on conflict (company_id, day) do update set open_jobs=excluded.open_jobs,
                       open_sales_jobs=excluded.open_sales_jobs, new_jobs=excluded.new_jobs,
                       closed_jobs=excluded.closed_jobs, open_candidates=excluded.open_candidates""")
    cur.execute("select count(*) from career.jobs where status='open'")
    st["open_jobs_total"] = cur.fetchone()[0]
    cur.execute("select count(*) from career.jobs where status='open' and role_family='sales'")
    st["open_sales_jobs"] = cur.fetchone()[0]
    cur.execute("select round(pg_database_size(current_database())/1e6, 1)")
    st["db_size_mb"] = float(cur.fetchone()[0])
    st["duration_s"] = int(time.monotonic() - t0)
    cur.execute("""update career.crawl_runs set finished_at=now(), boards_attempted=%s, boards_ok=%s, boards_failed=%s,
                     boards_skipped_robots=%s, boards_suspicious=%s, jobs_seen=%s, jobs_new=%s, jobs_changed=%s,
                     jobs_closed=%s, db_size_mb=%s, open_jobs_total=%s, duration_s=%s where id=%s""",
                (st["boards_attempted"], st["boards_ok"], st["boards_failed"], st["boards_skipped_robots"],
                 st["boards_suspicious"], st["jobs_seen"], st["jobs_new"], st["jobs_changed"], st["jobs_closed"],
                 st["db_size_mb"], st["open_jobs_total"], st["duration_s"], run_id))
    # private digest detail: which boards failed today
    cur.execute("""select c.name, b.ats, e.http_status, e.error from career.crawl_errors e
                   join career.boards b on b.id=e.board_id join career.companies c on c.id=b.company_id
                   where e.run_id=%s order by c.name""", (run_id,))
    failures = [dict(zip(("company", "ats", "http", "error"), r)) for r in cur.fetchall()]
    cur.execute("""select c.name, b.ats from career.boards b join career.companies c on c.id=b.company_id
                   where b.status='broken' order by c.name""")
    broken = [dict(zip(("company", "ats"), r)) for r in cur.fetchall()]
    db.commit()
    st["run_id"] = run_id
    day = dt.date.today().isoformat()
    os.makedirs(os.path.join(data_dir, "digest"), exist_ok=True)
    with open(os.path.join(data_dir, "digest", f"{day}.json"), "w") as f:
        json.dump({"date": day, "run": st, "failures": failures, "broken_boards": broken,
                   "db_limit_mb": 512, "note": "Counts from the official public job-board feeds only."}, f, indent=1)
    return st


def main():
    p = argparse.ArgumentParser()
    p.add_argument("data_dir")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--skip-if-done", action="store_true", help="backup schedule: skip if a run finished in the last 12 h")
    a = p.parse_args()
    with connect() as db:
        if a.skip_if_done:
            n = db.execute("""select count(*) from career.crawl_runs where kind='crawl' and boards_ok > 0
                              and finished_at > now() - interval '12 hours'""").fetchone()[0]
            if n:
                print(json.dumps({"skipped": "a run already finished in the last 12 hours"}), flush=True)
                return
        st = asyncio.run(crawl(db, a.data_dir, a.limit))
    print(json.dumps(st), flush=True)


if __name__ == "__main__":
    main()
