"""Applies migrations 001–004 to a real PostgreSQL and exercises them.

Supabase's ``auth`` schema is replaced by a minimal stand-in (users table and
``auth.uid()`` reading a session setting), which is enough to test row-level
security, storage-limit triggers and the job-queue functions as written.
Skipped unless CUTGUARD_TEST_DATABASE_URL points at a disposable server, e.g.
postgresql://cgtest:cgtest@localhost/postgres
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
ADMIN_URL = os.getenv("CUTGUARD_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="set CUTGUARD_TEST_DATABASE_URL to a disposable PostgreSQL server")
MIGRATIONS = sorted((Path(__file__).resolve().parents[1] / "supabase" / "migrations").glob("*.sql"))
MB = 1024 * 1024

AUTH_STUB = """
do $$ begin
  if not exists (select 1 from pg_roles where rolname='anon') then create role anon nologin; end if;
  if not exists (select 1 from pg_roles where rolname='authenticated') then create role authenticated nologin; end if;
  if not exists (select 1 from pg_roles where rolname='service_role') then create role service_role nologin bypassrls; end if;
end $$;
create schema auth;
create table auth.users (id uuid primary key);
create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema auth to authenticated, anon, service_role;
grant execute on function auth.uid() to authenticated, anon, service_role;
grant usage on schema public to authenticated, anon, service_role;
"""


@pytest.fixture(scope="module")
def db():
    name = f"cutguard_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'create database "{name}"')
    url = ADMIN_URL.rsplit("/", 1)[0] + f"/{name}"
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(AUTH_STUB)
    for migration in MIGRATIONS:
        conn.execute(migration.read_text())
    conn.execute("grant select, insert, update, delete on all tables in schema public to service_role")
    yield conn
    conn.close()
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'drop database "{name}" with (force)')


def user(db) -> str:
    uid = str(uuid.uuid4())
    db.execute("insert into auth.users values (%s)", (uid,))
    return uid


class As:
    """Run statements as an authenticated creator, under row-level security."""

    def __init__(self, db, uid):
        self.db, self.uid = db, uid

    def __enter__(self):
        self.db.execute("select set_config('request.jwt.claim.sub', %s, false)", (self.uid,))
        self.db.execute("set role authenticated")
        return self.db

    def __exit__(self, *exc):
        self.db.execute("reset role")
        self.db.execute("select set_config('request.jwt.claim.sub', '', false)")


def campaign(db, uid, name="Launch") -> str:
    with As(db, uid) as c:
        return str(c.execute("insert into campaigns(name) values (%s) returning id", (name,)).fetchone()[0])


def asset(db, campaign_id, size, kind="RAW") -> str:
    return str(db.execute("insert into assets(campaign_id, kind, object_path, original_name, sha256, bytes) values (%s,%s,'r2://b/k','a.mov',%s,%s) returning id",
                          (campaign_id, kind, "a" * 64, size)).fetchone()[0])


def test_rls_isolates_creators(db):
    alice, bob = user(db), user(db)
    alice_campaign = campaign(db, alice)
    with As(db, bob) as c:
        assert c.execute("select count(*) from campaigns where id=%s", (alice_campaign,)).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into assets(campaign_id, kind, object_path, original_name, sha256, bytes) values (%s,'RAW','x','x',%s,1)",
                      (alice_campaign, "a" * 64))
    with As(db, alice) as c:
        assert c.execute("select count(*) from campaigns where id=%s", (alice_campaign,)).fetchone()[0] == 1


def test_creators_cannot_call_worker_queue_functions(db):
    alice = user(db)
    with As(db, alice) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select * from claim_next_verification_run(900)")


def test_storage_limits_are_enforced_by_the_database(db):
    db.execute("delete from assets")
    creator = user(db)
    cid = campaign(db, creator)
    with pytest.raises(psycopg.errors.CheckViolation, match="512 MB"):
        asset(db, cid, 513 * MB)
    for _ in range(4):
        asset(db, cid, 500 * MB)
    with pytest.raises(psycopg.errors.CheckViolation, match="creator storage"):
        asset(db, cid, 100 * MB)  # 2000 MB + 100 MB > 2 GiB
    others = [campaign(db, user(db)) for _ in range(3)]
    for other in others[:2]:
        for _ in range(3):
            asset(db, other, 500 * MB)  # total now 5000 MB
    with pytest.raises(psycopg.errors.CheckViolation, match="shared"):
        asset(db, others[2], 200 * MB)
    db.execute("delete from assets")


def job(db, campaign_id, **fields) -> str:
    columns = {"campaign_id": campaign_id, "status": "QUEUED", **fields}
    names = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    return str(db.execute(f"insert into verification_runs({names}) values ({marks}) returning id", list(columns.values())).fetchone()[0])


def claim(db, lease=900):
    return db.execute("select id, attempts, detail from claim_next_verification_run(%s)", (lease,)).fetchall()


def test_job_is_claimed_once_and_stale_leases_are_recovered(db):
    db.execute("delete from verification_runs")
    cid = campaign(db, user(db))
    first = job(db, cid)
    rows = claim(db)
    assert [str(r[0]) for r in rows] == [first] and rows[0][1] == 1
    assert claim(db) == []  # nothing else is queued (concurrency = number of workers; see evaluation/db_concurrency.py)
    # Simulate a crashed worker: heartbeat older than the lease.
    db.execute("update verification_runs set heartbeat_at = now() - interval '20 minutes' where id=%s", (first,))
    again = claim(db)
    assert str(again[0][0]) == first and again[0][1] == 2 and "interruption" in again[0][2]


def test_interrupted_on_every_attempt_ends_as_failed(db):
    db.execute("delete from verification_runs")
    cid = campaign(db, user(db))
    run_id = job(db, cid, status="RUNNING", attempts=3, heartbeat_at="2020-01-01T00:00:00Z")
    assert claim(db) == []
    status, detail = db.execute("select status, detail from verification_runs where id=%s", (run_id,)).fetchone()
    assert status == "FAILED" and "interrupted" in detail


def test_failed_attempts_retry_with_backoff_then_stop(db):
    db.execute("delete from verification_runs")
    cid = campaign(db, user(db))
    run_id = job(db, cid)
    (rid, attempt, _), = claim(db)
    outcome = db.execute("select finish_failed_verification_run(%s, %s, 'network timeout', false)", (run_id, attempt)).fetchone()[0]
    assert outcome == "QUEUED"
    assert claim(db) == []  # backoff: not claimable yet
    db.execute("update verification_runs set not_before = now() - interval '1 second' where id=%s", (run_id,))
    (_, attempt2, _), = claim(db)
    assert attempt2 == 2
    # A stale callback from attempt 1 cannot overwrite attempt 2.
    assert db.execute("select finish_failed_verification_run(%s, 1, 'late', false)", (run_id,)).fetchone()[0] == "SUPERSEDED"
    assert db.execute("select finish_failed_verification_run(%s, %s, 'asset missing', true)", (run_id, attempt2)).fetchone()[0] == "FAILED"
    assert db.execute("select last_error from verification_runs where id=%s", (run_id,)).fetchone()[0] == "asset missing"


def test_expired_edit_with_revision_needs_revision_removed_first(db):
    """Reproduces the cleanup crash and checks the fixed deletion order."""
    db.execute("delete from verification_runs"); db.execute("delete from revisions"); db.execute("delete from assets")
    cid = campaign(db, user(db))
    edit = asset(db, cid, MB, kind="EDIT")
    revision = str(db.execute("insert into revisions(campaign_id, asset_id) values (%s,%s) returning id", (cid, edit)).fetchone()[0])
    run_id = job(db, cid, revision_id=revision, status="COMPLETE")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("delete from assets where id=%s", (edit,))  # what the old cleanup did
    db.execute("delete from revisions where asset_id=%s", (edit,))
    db.execute("delete from assets where id=%s", (edit,))
    assert db.execute("select revision_id, status from verification_runs where id=%s", (run_id,)).fetchone() == (None, "COMPLETE")
