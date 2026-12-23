"""Concurrency and isolation test of CutGuard's real database migrations.

Runs against a disposable PostgreSQL (never the live project):
    CUTGUARD_TEST_DATABASE_URL=postgresql://user:pass@localhost/postgres python evaluation/db_concurrency.py 10

* N creators act at the same time, each on their own connection, as Supabase's
  ``authenticated`` role under row-level security: create a campaign, save
  assets, queue a check.
* Each creator then tries to see and change every other creator's data.
* One creator fires several uploads at the same moment right at the storage limit.
* Three workers (service role) race to claim the queued checks.
Prints a JSON summary; any isolation or queue violation is counted, never hidden.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import psycopg

ADMIN_URL = os.environ["CUTGUARD_TEST_DATABASE_URL"]
MIGRATIONS = sorted((Path(__file__).resolve().parents[1] / "supabase" / "migrations").glob("*.sql"))
MB = 1024 * 1024
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_database_migrations import AUTH_STUB  # noqa: E402  (same Supabase auth stand-in as the test suite)


def connect(url):
    return psycopg.connect(url, autocommit=True)


def as_creator(conn, uid):
    conn.execute("select set_config('request.jwt.claim.sub', %s, false)", (uid,))
    conn.execute("set role authenticated")


def main(n: int) -> dict:
    name = f"cutguard_load_{uuid.uuid4().hex[:8]}"
    with connect(ADMIN_URL) as admin:
        admin.execute(f'create database "{name}"')
    url = ADMIN_URL.rsplit("/", 1)[0] + f"/{name}"
    report: dict = {"creators": n}
    try:
        setup = connect(url)
        setup.execute(AUTH_STUB)
        for m in MIGRATIONS:
            setup.execute(m.read_text())
        setup.execute("grant select, insert, update, delete on all tables in schema public to service_role")
        uids = [str(uuid.uuid4()) for _ in range(n)]
        for uid in uids:
            setup.execute("insert into auth.users values (%s)", (uid,))

        # 1. N creators at once: campaign, 3 assets, one queued check each
        mine: dict[str, dict] = {}
        errors: list[str] = []
        barrier = threading.Barrier(n)

        def creator(uid):
            try:
                c = connect(url); as_creator(c, uid)
                barrier.wait()
                cid = str(c.execute("insert into campaigns(name) values ('Load test') returning id").fetchone()[0])
                assets = [str(c.execute("insert into assets(campaign_id, kind, object_path, original_name, sha256, bytes) "
                                        "values (%s,%s,%s,'clip.mov',%s,%s) returning id",
                                        (cid, kind, f"r2://b/{uid}/{k}", "a" * 64, 60 * MB)).fetchone()[0])
                          for k, kind in enumerate(["GUIDE", "EDIT", "RAW"])]
                run = str(c.execute("insert into verification_runs(campaign_id, status, payload_json) values (%s,'QUEUED',%s) returning id",
                                    (cid, json.dumps({"requirements": [], "owner": uid}))).fetchone()[0])
                mine[uid] = {"campaign": cid, "assets": assets, "run": run}
                c.close()
            except Exception as exc:
                errors.append(f"{uid[:8]}: {exc!r}"[:200])

        t0 = time.time()
        threads = [threading.Thread(target=creator, args=(u,)) for u in uids]
        [t.start() for t in threads]; [t.join() for t in threads]
        report["concurrent_writes_seconds"] = round(time.time() - t0, 3)
        report["creator_write_errors"] = errors

        # 2. Isolation: every creator, at the same time, tries to read and change everyone else's rows
        leaks: list[str] = []
        barrier = threading.Barrier(n)

        def snoop(uid):
            c = connect(url); as_creator(c, uid)
            barrier.wait()
            own = mine[uid]
            seen = {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("campaigns", "assets", "verification_runs")}
            if seen != {"campaigns": 1, "assets": 3, "verification_runs": 1}:
                leaks.append(f"{uid[:8]} sees {seen}")
            for other, theirs in mine.items():
                if other == uid:
                    continue
                if c.execute("select count(*) from verification_runs where id=%s", (theirs["run"],)).fetchone()[0]:
                    leaks.append(f"{uid[:8]} can read another creator's run")
                if c.execute("update verification_runs set detail='tampered' where id=%s", (theirs["run"],)).rowcount:
                    leaks.append(f"{uid[:8]} changed another creator's run")
                if c.execute("delete from assets where id=%s", (theirs["assets"][0],)).rowcount:
                    leaks.append(f"{uid[:8]} deleted another creator's asset")
                try:
                    c.execute("insert into assets(campaign_id, kind, object_path, original_name, sha256, bytes) values (%s,'RAW','x','x',%s,1)",
                              (theirs["campaign"], "a" * 64))
                    leaks.append(f"{uid[:8]} wrote into another creator's campaign")
                except psycopg.errors.InsufficientPrivilege:
                    pass
            try:
                c.execute("select * from claim_next_verification_run(900)")
                leaks.append(f"{uid[:8]} could claim worker jobs")
            except psycopg.errors.InsufficientPrivilege:
                pass
            c.close()

        threads = [threading.Thread(target=snoop, args=(u,)) for u in uids]
        [t.start() for t in threads]; [t.join() for t in threads]
        report["isolation_violations"] = leaks
        report["cross_creator_attempts"] = n * (n - 1) * 4 + n

        # 3. Storage limit under a simultaneous burst: 6 x 400 MB at once for one creator (limit 2 GB, 180 MB used)
        burst_uid = uids[0]
        ok, refused = [], []
        barrier = threading.Barrier(6)

        def upload():
            c = connect(url); as_creator(c, burst_uid)
            barrier.wait()
            try:
                c.execute("insert into assets(campaign_id, kind, object_path, original_name, sha256, bytes) values (%s,'RAW','r2://b/burst','b.mov',%s,%s)",
                          (mine[burst_uid]["campaign"], "b" * 64, 400 * MB))
                ok.append(1)
            except psycopg.errors.CheckViolation:
                refused.append(1)
            c.close()

        threads = [threading.Thread(target=upload) for _ in range(6)]
        [t.start() for t in threads]; [t.join() for t in threads]
        used = setup.execute("select coalesce(sum(a.bytes),0) from assets a join campaigns c on c.id=a.campaign_id where c.owner_id=%s",
                             (burst_uid,)).fetchone()[0]
        report["storage_burst"] = {"accepted": len(ok), "refused": len(refused), "creator_total_mb": int(used // MB),
                                   "within_2gb_limit": used <= 2 * 1024 * MB}

        # 4. Queue: three workers race to claim; one check at a time system-wide
        processed: list[str] = []
        overlap = {"max_running": 0}
        lock = threading.Lock()

        def worker():
            c = connect(url); c.execute("set role service_role")
            idle = 0
            while idle < 3:
                rows = c.execute("select id from claim_next_verification_run(900)").fetchall()
                if not rows:
                    idle += 1; time.sleep(0.05); continue
                idle = 0
                running = c.execute("select count(*) from verification_runs where status='RUNNING'").fetchone()[0]
                with lock:
                    overlap["max_running"] = max(overlap["max_running"], running)
                    processed.append(str(rows[0][0]))
                time.sleep(0.05)   # the check itself
                c.execute("update verification_runs set status='COMPLETE', progress=1 where id=%s", (rows[0][0],))
            c.close()

        t0 = time.time()
        threads = [threading.Thread(target=worker) for _ in range(3)]
        [t.start() for t in threads]; [t.join() for t in threads]
        queued = {v["run"] for v in mine.values()}
        report["queue"] = {"jobs": len(queued), "processed": len(processed), "processed_twice": len(processed) - len(set(processed)),
                           "never_processed": len(queued - set(processed)), "max_running_at_once": overlap["max_running"],
                           "seconds": round(time.time() - t0, 2)}
        status = setup.execute("select status, count(*) from verification_runs group by status").fetchall()
        report["final_run_status"] = {s: k for s, k in status}
        setup.close()
    finally:
        with connect(ADMIN_URL) as admin:
            admin.execute(f'drop database "{name}" with (force)')
    return report


if __name__ == "__main__":
    for n in [int(x) for x in sys.argv[1:]] or [1, 3, 5, 10]:
        print(json.dumps(main(n)))
