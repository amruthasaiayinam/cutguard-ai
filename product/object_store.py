"""Private media storage abstraction for the private beta.

The default backend is intentionally local, preserving the current creator
workflow.  The R2 backend is activated only when its endpoint, bucket, and
credentials are supplied as deployment secrets.  It never exposes an R2 key to
the browser; downloads use short-lived presigned URLs generated server-side.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from urllib.parse import quote


class ObjectStoreError(RuntimeError):
    pass


class LocalObjectStore:
    """Development-only backend retaining media inside the ignored storage directory."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put_file(self, object_key: str, source: str | Path) -> str:
        destination = self.root / object_key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return str(destination)

    def local_path(self, object_path: str, destination: str | Path | None = None) -> Path:
        path = Path(object_path)
        if not path.is_file():
            raise ObjectStoreError("The locally stored media file is unavailable.")
        return path

    def signed_download_url(self, object_path: str, expires_seconds: int = 900) -> str:
        # Streamlit serves this local path only to the current local application.
        return str(self.local_path(object_path))

    def delete(self, object_path: str) -> None:
        path = self.local_path(object_path)
        path.unlink(missing_ok=True)


class R2ObjectStore:
    """S3-compatible private Cloudflare R2 backend.

    R2 credentials are used by the server or worker only.  The key is structured
    by authenticated user and campaign so operations remain auditable even
    before the database layer performs its separate RLS authorization.
    """

    def __init__(self) -> None:
        self.endpoint = os.getenv("R2_ENDPOINT")
        self.bucket = os.getenv("R2_BUCKET")
        access_key = os.getenv("R2_ACCESS_KEY_ID")
        secret_key = os.getenv("R2_SECRET_ACCESS_KEY")
        if not all((self.endpoint, self.bucket, access_key, secret_key)):
            raise ObjectStoreError("R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY are required for R2 storage.")
        try:
            import boto3
        except ImportError as exc:
            raise ObjectStoreError("Install boto3 to enable Cloudflare R2 storage.") from exc
        self.client = boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name="auto",
        )

    @staticmethod
    def object_key(owner_id: str, campaign_id: str, asset_id: str, original_name: str) -> str:
        safe_name = quote(Path(original_name).name, safe="._-")
        return f"private/{owner_id}/{campaign_id}/{asset_id}/{safe_name}"

    def put_file(self, object_key: str, source: str | Path) -> str:
        self.client.upload_file(str(source), self.bucket, object_key, ExtraArgs={"ServerSideEncryption": "AES256"})
        return f"r2://{self.bucket}/{object_key}"

    def local_path(self, object_path: str, destination: str | Path) -> Path:
        prefix = f"r2://{self.bucket}/"
        if not object_path.startswith(prefix):
            raise ObjectStoreError("Object path does not belong to the configured private R2 bucket.")
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket, object_path.removeprefix(prefix), str(target))
        return target

    def signed_download_url(self, object_path: str, expires_seconds: int = 900) -> str:
        prefix = f"r2://{self.bucket}/"
        if not object_path.startswith(prefix):
            raise ObjectStoreError("Object path does not belong to the configured private R2 bucket.")
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": object_path.removeprefix(prefix)},
            ExpiresIn=expires_seconds,
        )

    def delete(self, object_path: str) -> None:
        prefix = f"r2://{self.bucket}/"
        if not object_path.startswith(prefix):
            raise ObjectStoreError("Object path does not belong to the configured private R2 bucket.")
        self.client.delete_object(Bucket=self.bucket, Key=object_path.removeprefix(prefix))


def configured_object_store(local_root: str | Path):
    """Return the explicitly selected backend without silently falling back."""
    backend = os.getenv("CUTGUARD_OBJECT_STORE", "local").strip().lower()
    if backend == "local":
        return LocalObjectStore(local_root)
    if backend == "r2":
        return R2ObjectStore()
    raise ObjectStoreError("CUTGUARD_OBJECT_STORE must be 'local' or 'r2'.")
