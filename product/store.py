from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def password_hash(password: str, salt: bytes | None = None) -> str:
    """Scrypt is available in the standard library; never store plaintext passwords."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()
    return f"scrypt${salt.hex()}${digest}"


def password_matches(password: str, stored: str) -> bool:
    try:
        _, salt, expected = stored.split("$", 2)
        return secrets.compare_digest(password_hash(password, bytes.fromhex(salt)), stored)
    except (ValueError, TypeError):
        return False


class ProductStore:
    """SQLite development store with the same tenant boundaries required in production.

    It intentionally has no provider-specific code.  A Supabase repository can
    implement this small surface without changing the Streamlit or worker flows.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
              id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
              password_hash TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
              code_hash TEXT PRIMARY KEY, email TEXT NOT NULL,
              expires_at TEXT NOT NULL, accepted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS campaigns (
              id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id),
              name TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS assets (
              id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
              kind TEXT NOT NULL, object_path TEXT NOT NULL, original_name TEXT NOT NULL,
              sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, created_at TEXT NOT NULL, expires_at TEXT
            );
            CREATE TABLE IF NOT EXISTS revisions (
              id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
              asset_id TEXT NOT NULL REFERENCES assets(id), kind TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'DRAFT', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
              revision_id TEXT REFERENCES revisions(id), status TEXT NOT NULL,
              progress REAL NOT NULL DEFAULT 0, detail TEXT, result_json TEXT,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS feedback (
              id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
              user_id TEXT NOT NULL REFERENCES users(id), message TEXT NOT NULL,
              result_id TEXT, created_at TEXT NOT NULL
            );
            """)
            if "expires_at" not in {row[1] for row in db.execute("PRAGMA table_info(assets)").fetchall()}:
                db.execute("ALTER TABLE assets ADD COLUMN expires_at TEXT")
            job_columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)").fetchall()}
            if "mode" not in job_columns:
                db.execute("ALTER TABLE jobs ADD COLUMN mode TEXT NOT NULL DEFAULT 'BRAND_COMPLIANCE'")
            if "payload_json" not in job_columns:
                db.execute("ALTER TABLE jobs ADD COLUMN payload_json TEXT")

    @staticmethod
    def _id(prefix: str) -> str:
        return f"{prefix}_{secrets.token_urlsafe(12)}"

    def create_invite(self, email: str, days: int = 7) -> str:
        code = secrets.token_urlsafe(24)
        with self.connection() as db:
            db.execute("INSERT INTO invites VALUES (?,?,?,NULL)", (
                hashlib.sha256(code.encode()).hexdigest(), email.lower().strip(),
                (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(),
            ))
        return code

    def accept_invite(self, email: str, code: str, password: str) -> str:
        email = email.lower().strip()
        if len(password) < 12:
            raise ValueError("Use a password with at least 12 characters.")
        code_hash = hashlib.sha256(code.encode()).hexdigest()
        with self.connection() as db:
            invite = db.execute("SELECT * FROM invites WHERE code_hash=?", (code_hash,)).fetchone()
            if not invite or invite["email"] != email or invite["accepted_at"] or invite["expires_at"] <= now():
                raise ValueError("This invite is invalid, expired, or already used.")
            user_id = self._id("usr")
            db.execute("INSERT INTO users VALUES (?,?,?,?)", (user_id, email, password_hash(password), now()))
            db.execute("UPDATE invites SET accepted_at=? WHERE code_hash=?", (now(), code_hash))
            return user_id

    def authenticate(self, email: str, password: str) -> dict[str, str] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM users WHERE email=?", (email.lower().strip(),)).fetchone()
        if row and password_matches(password, row["password_hash"]):
            return {"id": row["id"], "email": row["email"]}
        return None

    def create_campaign(self, owner_id: str, name: str) -> str:
        campaign_id = self._id("cmp")
        with self.connection() as db:
            db.execute("INSERT INTO campaigns VALUES (?,?,?,?,?)", (campaign_id, owner_id, name.strip() or "Untitled campaign", now(), now()))
        return campaign_id

    def campaigns_for(self, owner_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM campaigns WHERE owner_id=? ORDER BY updated_at DESC", (owner_id,)).fetchall()
        return [dict(row) for row in rows]

    def campaign_for(self, owner_id: str, campaign_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM campaigns WHERE id=? AND owner_id=?", (campaign_id, owner_id)).fetchone()
        return dict(row) if row else None

    def add_asset(self, owner_id: str, campaign_id: str, kind: str, object_path: str, original_name: str, digest: str, size: int, expires_at: str | None = None) -> str:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        asset_id = self._id("ast")
        with self.connection() as db:
            db.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?)", (asset_id, campaign_id, kind, object_path, original_name, digest, size, now(), expires_at))
            db.execute("UPDATE campaigns SET updated_at=? WHERE id=?", (now(), campaign_id))
        return asset_id

    def assets_for(self, owner_id: str, campaign_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        query = "SELECT * FROM assets WHERE campaign_id=?" + (" AND kind=?" if kind else "") + " ORDER BY created_at"
        args = (campaign_id, kind) if kind else (campaign_id,)
        with self.connection() as db:
            rows = db.execute(query, args).fetchall()
        return [dict(row) for row in rows]

    def storage_used(self, owner_id: str) -> int:
        with self.connection() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(a.bytes), 0) FROM assets a JOIN campaigns c ON c.id=a.campaign_id WHERE c.owner_id=?",
                (owner_id,),
            ).fetchone()
        return int(row[0] or 0)

    def total_storage_used(self) -> int:
        with self.connection() as db:
            row = db.execute("SELECT COALESCE(SUM(bytes), 0) FROM assets").fetchone()
        return int(row[0] or 0)

    def update_asset_object_path(self, owner_id: str, campaign_id: str, asset_id: str, object_path: str) -> None:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        with self.connection() as db:
            db.execute("UPDATE assets SET object_path=? WHERE id=? AND campaign_id=?", (object_path, asset_id, campaign_id))

    def expired_assets_for(self, owner_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT a.* FROM assets a JOIN campaigns c ON c.id=a.campaign_id "
                "WHERE c.owner_id=? AND a.expires_at IS NOT NULL AND a.expires_at<=?",
                (owner_id, now()),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_asset(self, owner_id: str, asset_id: str) -> None:
        """Delete an owned asset and the revision rows that point at it.

        Revisions reference their asset without ON DELETE CASCADE, so deleting
        an expired finished edit first detaches its job history, then removes
        the revisions, then the asset itself.
        """
        with self.connection() as db:
            owned = db.execute(
                "SELECT a.id FROM assets a JOIN campaigns c ON c.id=a.campaign_id WHERE a.id=? AND c.owner_id=?",
                (asset_id, owner_id),
            ).fetchone()
            if not owned:
                return
            db.execute("UPDATE jobs SET revision_id=NULL WHERE revision_id IN (SELECT id FROM revisions WHERE asset_id=?)", (asset_id,))
            db.execute("DELETE FROM revisions WHERE asset_id=?", (asset_id,))
            db.execute("DELETE FROM assets WHERE id=?", (asset_id,))

    def create_revision(self, owner_id: str, campaign_id: str, asset_id: str, kind: str = "EDIT") -> str:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        revision_id = self._id("rev")
        with self.connection() as db:
            db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?)", (revision_id, campaign_id, asset_id, kind, "DRAFT", now()))
        return revision_id

    def revisions_for(self, owner_id: str, campaign_id: str) -> list[dict[str, Any]]:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        with self.connection() as db:
            rows = db.execute("SELECT r.*, a.original_name FROM revisions r JOIN assets a ON a.id=r.asset_id WHERE r.campaign_id=? ORDER BY r.created_at DESC", (campaign_id,)).fetchall()
        return [dict(row) for row in rows]

    def revision_for(self, owner_id: str, campaign_id: str, revision_id: str) -> dict[str, Any] | None:
        if not self.campaign_for(owner_id, campaign_id):
            return None
        with self.connection() as db:
            row = db.execute("SELECT r.*, a.object_path, a.original_name FROM revisions r JOIN assets a ON a.id=r.asset_id WHERE r.id=? AND r.campaign_id=?", (revision_id, campaign_id)).fetchone()
        return dict(row) if row else None

    def approve_baseline(self, owner_id: str, campaign_id: str, revision_id: str) -> None:
        if not self.revision_for(owner_id, campaign_id, revision_id):
            raise PermissionError("Revision is unavailable in this workspace.")
        with self.connection() as db:
            db.execute("UPDATE revisions SET status='SUPERSEDED' WHERE campaign_id=? AND status='BASELINE'", (campaign_id,))
            db.execute("UPDATE revisions SET status='BASELINE' WHERE id=?", (revision_id,))

    def baseline_for(self, owner_id: str, campaign_id: str) -> dict[str, Any] | None:
        if not self.campaign_for(owner_id, campaign_id):
            return None
        with self.connection() as db:
            row = db.execute("SELECT r.*, a.object_path, a.original_name FROM revisions r JOIN assets a ON a.id=r.asset_id WHERE r.campaign_id=? AND r.status='BASELINE' ORDER BY r.created_at DESC LIMIT 1", (campaign_id,)).fetchone()
        return dict(row) if row else None

    def start_job(self, owner_id: str, campaign_id: str, revision_id: str | None = None,
                  mode: str = "BRAND_COMPLIANCE", payload: dict[str, Any] | None = None) -> str:
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        job_id = self._id("job")
        with self.connection() as db:
            db.execute("INSERT INTO jobs (id,campaign_id,revision_id,status,progress,detail,result_json,created_at,updated_at,mode,payload_json) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (job_id, campaign_id, revision_id, "RUNNING", 0.0, "Queued", None, now(), now(), mode,
                        json.dumps(payload) if payload is not None else None))
        return job_id

    def update_job(self, job_id: str, status: str, progress: float, detail: str, result: Any | None = None) -> None:
        with self.connection() as db:
            db.execute("UPDATE jobs SET status=?,progress=?,detail=?,result_json=?,updated_at=? WHERE id=?", (status, progress, detail, json.dumps(result) if result is not None else None, now(), job_id))

    def _run_row(self, row) -> dict[str, Any]:
        item = dict(row)
        for key in ("payload_json", "result_json"):
            item[key] = json.loads(item[key]) if item.get(key) else None
        return item

    def runs_for(self, owner_id: str, campaign_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """Newest first; only the owner's campaign."""
        if not self.campaign_for(owner_id, campaign_id):
            return []
        with self.connection() as db:
            rows = db.execute("SELECT * FROM jobs WHERE campaign_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?", (campaign_id, limit)).fetchall()
        return [self._run_row(r) for r in rows]

    def job_for(self, owner_id: str, job_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT j.* FROM jobs j JOIN campaigns c ON c.id=j.campaign_id WHERE j.id=? AND c.owner_id=?", (job_id, owner_id)).fetchone()
        return self._run_row(row) if row else None

    def add_feedback(self, owner_id: str, campaign_id: str, message: str, result_id: str | None = None) -> str:
        if not message.strip():
            raise ValueError("Feedback cannot be empty.")
        if not self.campaign_for(owner_id, campaign_id):
            raise PermissionError("Campaign is unavailable in this workspace.")
        feedback_id = self._id("fb")
        with self.connection() as db:
            db.execute("INSERT INTO feedback VALUES (?,?,?,?,?,?)", (feedback_id, campaign_id, owner_id, message.strip(), result_id, now()))
        return feedback_id
