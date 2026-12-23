"""Interruption-safe saving of creator media.

Streamlit can stop a script run at any moment (for example when the creator
adds the next file while a large upload is still in progress).  The previous
order (insert the row with a local path, upload, then update the row) left
half-saved rows and duplicates when that happened.

Order now:
1. If this exact file (same SHA-256) is already saved for the campaign, reuse it.
2. Upload to private storage at a key derived from the content hash, so a
   repeated upload overwrites the same object instead of creating another.
3. Insert ONE row that already holds the final storage location.

An interruption before step 3 leaves at most an unreferenced private object,
which the bucket's 7-day lifecycle rule removes; it never leaves a row that
points at a file the server does not have.
"""
from __future__ import annotations

from pathlib import Path


def persist_media(store, object_store, owner_id: str, campaign_id: str, kind: str, path: Path, original_name: str,
                  size: int, digest: str, expires_at: str | None, remote: bool) -> tuple[str, bool]:
    """Save one media file for a campaign.  Returns (asset_id, created_now)."""
    for asset in store.assets_for(owner_id, campaign_id, kind):
        if asset["sha256"] == digest and (not remote or str(asset["object_path"]).startswith("r2://")):
            return asset["id"], False
    object_path = str(path)
    if remote:
        key = object_store.object_key(owner_id, campaign_id, digest[:24], original_name)
        object_path = object_store.put_file(key, path)
    return store.add_asset(owner_id, campaign_id, kind, object_path, original_name, digest, size, expires_at), True
