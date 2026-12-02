"""Lifecycle tests against a throwaway Postgres (set TEST_DATABASE_URL); skipped otherwise."""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import httpx, pytest

DB = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")

from ci.crawl import run as crawl_run
from ci.crawl.normalize import parse_location
from ci.http import PoliteClient

FEED = {"jobs": []}
FAIL = {"on": False}


def make_client():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if FAIL["on"]:
            return httpx.Response(500, text="err")
        return httpx.Response(200, json=FEED)
    c = PoliteClient()
    c.min_interval = 0.0
    c.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


def jobs(n, start=1):
    return [{"id": i, "title": f"Enterprise Account Executive {i}", "location": {"name": "Remote - US"},
             "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{i}"} for i in range(start, start + n)]


@pytest.fixture()
def env(monkeypatch):
    import psycopg
    os.environ["DATABASE_URL"] = DB
    monkeypatch.setattr(crawl_run, "PoliteClient", make_client)
    d = tempfile.mkdtemp()
    open(os.path.join(d, "settings.yaml"), "w").write("crawl: {close_after_missed_runs: 2, suspicious_drop_ratio: 0.8}\n")
    db = psycopg.connect(DB)
    cur = db.cursor()
    cur.execute("truncate career.job_events, career.jobs, career.crawl_errors, career.crawl_runs, "
                "career.company_daily_stats, career.boards, career.companies restart identity cascade")
    cur.execute("insert into career.companies (name, domain, source) values ('Acme', 'acme.test', 'test') returning id")
    cid = cur.fetchone()[0]
    cur.execute("insert into career.boards (company_id, ats, token, status) values (%s,'greenhouse','acme','ok') returning id", (cid,))
    bid = cur.fetchone()[0]
    db.commit()
    yield db, d, bid
    db.close()


def go(db, d):
    return asyncio.run(crawl_run.crawl(db, d))


def q(db, sql, *a):
    cur = db.cursor(); cur.execute(sql, a); return cur.fetchall()


def age_board(db, bid):
    db.cursor().execute("update career.boards set last_success_at = now() - interval '1 day' where id=%s", (bid,)); db.commit()


def test_lifecycle(env):
    db, d, bid = env
    FAIL["on"] = False
    FEED["jobs"] = jobs(12)
    st = go(db, d)
    assert st["jobs_new"] == 12 and st["boards_ok"] == 1
    st = go(db, d)                                  # same-day re-run: nothing new, no events
    assert st["jobs_new"] == 0 and q(db, "select count(*) from career.job_events")[0][0] == 12
    FEED["jobs"] = jobs(11)                         # job 12 disappears
    st = go(db, d)                                  # same-day re-run does not count as missed
    assert q(db, "select missed_runs from career.jobs where ats_job_id='12'")[0][0] == 0
    age_board(db, bid); go(db, d)
    assert q(db, "select missed_runs, status from career.jobs where ats_job_id='12'")[0] == (1, "open")
    age_board(db, bid); st = go(db, d)
    assert st["jobs_closed"] == 1
    assert q(db, "select status from career.jobs where ats_job_id='12'")[0][0] == "closed"
    FEED["jobs"] = jobs(12)                         # comes back
    age_board(db, bid); go(db, d)
    assert q(db, "select status from career.jobs where ats_job_id='12'")[0][0] == "open"
    assert q(db, "select count(*) from career.job_events where kind='reopened'")[0][0] == 1
    FEED["jobs"][0]["title"] = "Strategic Account Executive 1"
    age_board(db, bid); st = go(db, d)
    assert st["jobs_changed"] == 1


def test_failure_and_drop_change_nothing(env):
    db, d, bid = env
    FAIL["on"] = False
    FEED["jobs"] = jobs(20)
    go(db, d)
    FAIL["on"] = True
    for _ in range(3):
        age_board(db, bid); st = go(db, d)
    assert st["boards_failed"] == 1
    assert q(db, "select count(*) from career.jobs where status='open'")[0][0] == 20
    assert q(db, "select status, consecutive_failures from career.boards")[0] == ("broken", 3)
    FAIL["on"] = False
    db.cursor().execute("update career.boards set status='ok', consecutive_failures=0"); db.commit()
    FEED["jobs"] = jobs(2)                          # 20 -> 2 is a suspicious drop
    age_board(db, bid); st = go(db, d)
    assert st["boards_suspicious"] == 1
    assert q(db, "select count(*) from career.jobs where status='open'")[0][0] == 20
    assert q(db, "select max(missed_runs) from career.jobs")[0][0] == 0


def test_location_rules():
    assert parse_location("Remote", None)[3] == "unknown"
    assert parse_location("Remote - US", None)[3] == "remote_us"
    assert parse_location("Sarasota, FL", None)[:3] == ("Sarasota", "FL", "US")


def test_robots_backoff_never_breaks_board(env, monkeypatch):
    db, d, bid = env
    async def blocked(c, token, region="us"):
        return False, [], {"http": -1, "error": "robots.txt disallows"}
    monkeypatch.setitem(crawl_run.CONNECTORS, "greenhouse", blocked)
    for _ in range(4):
        st = go(db, d)
    assert st["boards_skipped_robots"] == 1
    assert q(db, "select status, consecutive_failures from career.boards")[0] == ("ok", 0)
