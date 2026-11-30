"""Load the private profile (profile.yaml from the private data repo) into career.resume.

Prints pass/fail lines and counts only. Never prints profile contents.
Usage: python scripts/load_profile.py <data_repo_dir>
"""
import json, os, sys
import yaml, psycopg


def render(p):
    out = [p.get("name", ""), p.get("headline", ""), ""]
    for e in p.get("experience", []):
        out.append(f"{e.get('company', '')} | {e.get('title', '')} | {e.get('start', '')} to {e.get('end', '')}")
        if e.get("notes"):
            out.append(f"  {e['notes']}")
        out += [f"  - {h}" for h in e.get("highlights", [])]
    out += ["", "Core competencies: " + ", ".join(p.get("core_competencies", []))]
    return "\n".join(out)


def main(data_dir):
    p = yaml.safe_load(open(os.path.join(data_dir, "profile.yaml")))
    summ = json.load(open(os.path.join(data_dir, "resume_summary.json")))
    rules = p.get("automation_rules", {})
    ok = True
    checks = {
        "profile version is int": isinstance(p.get("version"), int),
        "has experience": len(p.get("experience", [])) > 0,
        "summary matches profile version": summ.get("profile_version") == p.get("version"),
        "auto-apply off": rules.get("auto_apply") is False,
        "no contacting anyone": rules.get("contact_recruiters") is False and rules.get("message_anyone") is False,
    }
    for k, v in checks.items():
        print(f"profile check '{k}': {'PASS' if v else 'FAIL'}")
        ok &= v
    if not ok:
        return False
    v = p["version"]
    prof = json.dumps(p, default=str)
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        cur = db.cursor()
        cur.execute("insert into career.profile_history (version, profile) values (%s, %s) "
                    "on conflict (version) do nothing", (v, prof))
        cur.execute("""insert into career.resume (id, text, summary, version, profile) values (1, %s, %s, %s, %s)
                       on conflict (id) do update set text=excluded.text, summary=excluded.summary,
                       version=excluded.version, profile=excluded.profile, updated_at=now()
                       where coalesce(career.resume.version, 0) <= excluded.version""",
                    (render(p), json.dumps(summ), v, prof))
        db.commit()
        cur.execute("select version, length(text) > 0, profile is not null from career.resume where id = 1")
        r = cur.fetchone()
        good = r is not None and r[0] == v and r[1] and r[2]
        print(f"profile version {v} stored in DB: {'PASS' if good else 'FAIL'}")
        ok &= good
        cur.execute("select count(*) from career.profile_history")
        print(f"profile history rows: {cur.fetchone()[0]}")
        cur.execute("select count(*) from career.job_dashboard")
        print(f"dashboard view readable (rows: {cur.fetchone()[0]}): PASS")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1]) else 1)
