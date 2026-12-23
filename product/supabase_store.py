"""Supabase-backed repository used when CUTGUARD_STORE_BACKEND=supabase.

The Streamlit server uses the creator's short-lived Supabase session for every
database call.  Consequently, RLS remains the final tenant boundary even if a
future UI bug sends another campaign identifier.  No service-role key is used
for normal creator workflows.
"""
from __future__ import annotations

import os
from typing import Any


class SupabaseStore:
    def __init__(self) -> None:
        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_ANON_KEY")
        if not url or not key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY are required for the Supabase store.")
        try:
            from supabase import create_client
        except ImportError as exc:  # keeps the existing local application usable
            raise RuntimeError("Install the optional 'supabase' package to enable the Supabase store.") from exc
        self.client = create_client(url, key)
        self.user: dict[str, str] | None = None

    def authenticate(self, email: str, password: str) -> dict[str, str] | None:
        try:
            response = self.client.auth.sign_in_with_password({"email": email, "password": password})
            if not response.user or not response.session:
                return None
            self.user = {"id": response.user.id, "email": response.user.email or email.lower().strip()}
            return self.user
        except Exception:
            return None

    def restore_session(self, access_token: str, refresh_token: str) -> dict[str, str] | None:
        try:
            response = self.client.auth.set_session(access_token, refresh_token)
            if not response.user:
                return None
            self.user = {"id": response.user.id, "email": response.user.email or ""}
            return self.user
        except Exception:
            return None

    def session_tokens(self) -> tuple[str, str] | None:
        session = self.client.auth.get_session()
        if not session:
            return None
        return session.access_token, session.refresh_token

    def sign_out(self) -> None:
        self.client.auth.sign_out()
        self.user = None

    def _assert_owner(self, owner_id: str) -> None:
        if not self.user or self.user["id"] != owner_id:
            raise PermissionError("Your secure session does not own this workspace.")

    @staticmethod
    def _rows(response: Any) -> list[dict[str, Any]]:
        return list(response.data or [])

    def create_campaign(self, owner_id: str, name: str) -> str:
        self._assert_owner(owner_id)
        row = self.client.table("campaigns").insert({"name": name.strip() or "Untitled campaign"}).execute().data[0]
        return row["id"]

    def campaigns_for(self, owner_id: str) -> list[dict[str, Any]]:
        self._assert_owner(owner_id)
        return self._rows(self.client.table("campaigns").select("*").order("updated_at", desc=True).execute())

    def campaign_for(self, owner_id: str, campaign_id: str) -> dict[str, Any] | None:
        self._assert_owner(owner_id)
        rows = self._rows(self.client.table("campaigns").select("*").eq("id", campaign_id).limit(1).execute())
        return rows[0] if rows else None

    def add_asset(self, owner_id: str, campaign_id: str, kind: str, object_path: str, original_name: str, digest: str, size: int, expires_at: str | None = None) -> str:
        self._assert_owner(owner_id)
        row = self.client.table("assets").insert({"campaign_id": campaign_id, "kind": kind, "object_path": object_path, "original_name": original_name, "sha256": digest, "bytes": size, "expires_at": expires_at}).execute().data[0]
        return row["id"]

    def assets_for(self, owner_id: str, campaign_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        self._assert_owner(owner_id)
        query = self.client.table("assets").select("*").eq("campaign_id", campaign_id).order("created_at")
        if kind:
            query = query.eq("kind", kind)
        return self._rows(query.execute())

    def storage_used(self, owner_id: str) -> int:
        self._assert_owner(owner_id)
        campaign_ids = [row["id"] for row in self.campaigns_for(owner_id)]
        if not campaign_ids:
            return 0
        rows = self._rows(self.client.table("assets").select("bytes").in_("campaign_id", campaign_ids).execute())
        return sum(int(row["bytes"] or 0) for row in rows)

    def total_storage_used(self) -> int:
        """Read the aggregate exposed by a narrowly scoped database RPC.

        The authenticated creator never receives another creator's assets, only
        the total required to enforce the product-wide beta quota.
        """
        response = self.client.rpc("application_storage_used").execute()
        return int(response.data or 0)

    def update_asset_object_path(self, owner_id: str, campaign_id: str, asset_id: str, object_path: str) -> None:
        self._assert_owner(owner_id)
        self.client.table("assets").update({"object_path": object_path}).eq("id", asset_id).eq("campaign_id", campaign_id).execute()

    def expired_assets_for(self, owner_id: str) -> list[dict[str, Any]]:
        self._assert_owner(owner_id)
        from datetime import datetime, timezone
        return self._rows(
            self.client.table("assets").select("*").lte("expires_at", datetime.now(timezone.utc).isoformat()).execute()
        )

    def delete_asset(self, owner_id: str, asset_id: str) -> None:
        """Revisions use ON DELETE RESTRICT on their asset, so remove them first.

        RLS limits both deletes to the signed-in creator's campaigns.  Runs keep
        their results; their revision_id becomes NULL (ON DELETE SET NULL).
        """
        self._assert_owner(owner_id)
        self.client.table("revisions").delete().eq("asset_id", asset_id).execute()
        self.client.table("assets").delete().eq("id", asset_id).execute()

    def create_revision(self, owner_id: str, campaign_id: str, asset_id: str, kind: str = "EDIT") -> str:
        self._assert_owner(owner_id)
        row = self.client.table("revisions").insert({"campaign_id": campaign_id, "asset_id": asset_id, "kind": kind}).execute().data[0]
        return row["id"]

    def revisions_for(self, owner_id: str, campaign_id: str) -> list[dict[str, Any]]:
        self._assert_owner(owner_id)
        rows = self._rows(self.client.table("revisions").select("*, assets(original_name)").eq("campaign_id", campaign_id).order("created_at", desc=True).execute())
        for row in rows:
            asset = row.pop("assets", {}) or {}
            row.update(asset)
        return rows

    def revision_for(self, owner_id: str, campaign_id: str, revision_id: str) -> dict[str, Any] | None:
        self._assert_owner(owner_id)
        rows = self._rows(self.client.table("revisions").select("*, assets(object_path,original_name)").eq("campaign_id", campaign_id).eq("id", revision_id).limit(1).execute())
        if not rows:
            return None
        row = rows[0]
        asset = row.pop("assets", {}) or {}
        return {**row, **asset}

    def approve_baseline(self, owner_id: str, campaign_id: str, revision_id: str) -> None:
        self._assert_owner(owner_id)
        self.client.table("revisions").update({"status": "SUPERSEDED"}).eq("campaign_id", campaign_id).eq("status", "BASELINE").execute()
        self.client.table("revisions").update({"status": "BASELINE"}).eq("campaign_id", campaign_id).eq("id", revision_id).execute()

    def baseline_for(self, owner_id: str, campaign_id: str) -> dict[str, Any] | None:
        self._assert_owner(owner_id)
        rows = self._rows(self.client.table("revisions").select("*, assets(object_path,original_name)").eq("campaign_id", campaign_id).eq("status", "BASELINE").order("created_at", desc=True).limit(1).execute())
        if not rows:
            return None
        row = rows[0]; asset = row.pop("assets", {}) or {}
        return {**row, **asset}

    def start_job(self, owner_id: str, campaign_id: str, revision_id: str | None = None,
                  mode: str = "BRAND_COMPLIANCE", payload: dict[str, Any] | None = None) -> str:
        self._assert_owner(owner_id)
        row = {"campaign_id": campaign_id, "revision_id": revision_id, "status": "RUNNING", "progress": 0, "detail": "Queued", "mode": mode}
        if payload is not None:
            row["payload_json"] = payload
        return self.client.table("verification_runs").insert(row).execute().data[0]["id"]

    _RUN_COLUMNS = "id,campaign_id,revision_id,mode,status,progress,detail,payload_json,result_json,created_at"

    def runs_for(self, owner_id: str, campaign_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """Newest first.  Row-level security limits this to the signed-in owner's campaigns."""
        self._assert_owner(owner_id)
        return self._rows(self.client.table("verification_runs").select(self._RUN_COLUMNS).eq("campaign_id", campaign_id)
                          .order("created_at", desc=True).limit(limit).execute())

    def job_for(self, owner_id: str, job_id: str) -> dict[str, Any] | None:
        self._assert_owner(owner_id)
        rows = self._rows(self.client.table("verification_runs").select(self._RUN_COLUMNS).eq("id", job_id).limit(1).execute())
        return rows[0] if rows else None

    def enqueue_job(self, owner_id: str, campaign_id: str, payload: dict[str, Any], revision_id: str | None = None) -> str:
        self._assert_owner(owner_id)
        row = self.client.table("verification_runs").insert({
            "campaign_id": campaign_id, "revision_id": revision_id, "status": "QUEUED",
            "progress": 0, "detail": "Queued for private worker", "payload_json": payload,
        }).execute().data[0]
        return row["id"]

    def update_job(self, job_id: str, status: str, progress: float, detail: str, result: Any | None = None) -> None:
        data: dict[str, Any] = {"status": status, "progress": progress, "detail": detail}
        if result is not None:
            data["result_json"] = result
        self.client.table("verification_runs").update(data).eq("id", job_id).execute()

    def add_feedback(self, owner_id: str, campaign_id: str, message: str, result_id: str | None = None) -> str:
        self._assert_owner(owner_id)
        row = self.client.table("feedback").insert({"campaign_id": campaign_id, "message": message.strip(), "result_id": result_id}).execute().data[0]
        return row["id"]
