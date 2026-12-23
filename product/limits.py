"""Private-beta media limits enforced before files are staged for processing."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

GIB = 1024 ** 3
MAX_UPLOAD_MB = int(os.getenv("CUTGUARD_MAX_UPLOAD_MB", "512"))
# The application-wide ceiling is the cost-control promise made for the beta.
# A separate creator allowance prevents one invitee consuming the whole pool.
MAX_GLOBAL_STORAGE_BYTES = int(os.getenv("CUTGUARD_MAX_GLOBAL_STORAGE_BYTES", str(5 * GIB)))
MAX_CREATOR_STORAGE_BYTES = int(os.getenv("CUTGUARD_MAX_CREATOR_STORAGE_BYTES", str(2 * GIB)))
# Backwards-compatible export for existing UI/tests that referred to the old
# single limit as MAX_STORAGE_BYTES.
MAX_STORAGE_BYTES = MAX_CREATOR_STORAGE_BYTES
RETENTION_DAYS = int(os.getenv("CUTGUARD_RETENTION_DAYS", "7"))


def expires_at() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=RETENTION_DAYS)).isoformat()


def human_bytes(value: int) -> str:
    return f"{value / GIB:.1f} GB" if value >= GIB else f"{value / (1024 ** 2):.0f} MB"


def validate_upload(size: int, creator_stored: int = 0, application_stored: int = 0) -> None:
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"Each file is limited to {MAX_UPLOAD_MB} MB for this private beta.")
    if creator_stored + size > MAX_CREATOR_STORAGE_BYTES:
        raise ValueError(
            f"This upload would exceed the {human_bytes(MAX_CREATOR_STORAGE_BYTES)} creator storage limit. "
            "Delete older media or wait for its seven-day automatic expiry."
        )
    if application_stored + size > MAX_GLOBAL_STORAGE_BYTES:
        raise ValueError(
            f"This upload would exceed the shared {human_bytes(MAX_GLOBAL_STORAGE_BYTES)} private-beta storage limit. "
            "Try again after expired media is removed."
        )
