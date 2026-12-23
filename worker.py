"""Single-concurrency private-beta verification worker.

Run only with server-side deployment secrets.  It claims one queued job at a
time through a lease (``claim_next_verification_run``), downloads only that
job's creator assets to temporary disk, heart-beats while it works, and writes
progress/results back to Supabase.  It never exposes storage keys to the
browser and never sends frames externally unless the job records consent.

Failure handling
----------------
* A *permanent* error (missing or foreign asset, invalid payload) ends the job.
* Any other error re-queues it with a growing delay, up to ``max_attempts``.
* If the process dies mid-job, the lease expires and the next claim restarts
  the job; a job interrupted on every attempt is failed with an explanation.
* Expired-media cleanup handles each asset independently and can never stop
  the worker loop.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import config
from agents.coordinator import CutGuardCoordinator
from product.object_store import configured_object_store
from schemas import Requirement
from video_engine.ocr import read_frames

log = logging.getLogger("cutguard.worker")
LEASE_SECONDS = int(os.getenv("CUTGUARD_JOB_LEASE_SECONDS", "900"))


class PermanentJobError(RuntimeError):
    """Retrying cannot help (bad payload, missing or foreign asset)."""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def service_client():
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is required by the background worker only.")
    from supabase import create_client
    return create_client(os.environ["SUPABASE_URL"], key)


def load_assets(client, job: dict, payload: dict) -> tuple[dict, list[str], str, str | None]:
    try:
        source_ids = list(payload.get("source_asset_ids") or [])
        revision_id = payload["revision_asset_id"]
        baseline_id = payload.get("baseline_asset_id")
    except (KeyError, TypeError) as exc:
        raise PermanentJobError(f"Invalid job payload: {exc}") from exc
    wanted = [*source_ids, revision_id, *([baseline_id] if baseline_id else [])]
    assets = client.table("assets").select("*").in_("id", wanted).execute().data or []
    by_id = {asset["id"]: asset for asset in assets}
    if set(wanted) != set(by_id):
        raise PermanentJobError("One or more queued campaign assets are unavailable (they may have expired).")
    # The service role bypasses row-level security, so the worker itself must
    # refuse assets that belong to a different campaign than the job.
    if any(asset["campaign_id"] != job["campaign_id"] for asset in by_id.values()):
        raise PermanentJobError("Job references media outside its campaign.")
    return by_id, source_ids, revision_id, baseline_id


def process_one_job(client, embedder=None) -> bool:
    claimed = client.rpc("claim_next_verification_run", {"lease_seconds": LEASE_SECONDS}).execute().data or []
    if not claimed:
        return False
    job = claimed[0]
    attempt = job.get("attempts", 1)
    payload = job.get("payload_json") or {}
    job_dir = config.CACHE / "worker" / job["id"]

    def write(fields: dict) -> None:
        # Guarded by attempt number: a superseded attempt cannot overwrite a newer one.
        client.table("verification_runs").update(fields).eq("id", job["id"]).eq("attempts", attempt).execute()

    try:
        try:
            requirements = [Requirement.model_validate(item) for item in payload["requirements"]]
        except Exception as exc:
            raise PermanentJobError(f"Invalid requirements in job payload: {exc}") from exc
        asset_by_id, source_ids, revision_id, baseline_id = load_assets(client, job, payload)
        store = configured_object_store(config.STORAGE / "private_media")

        def local(asset_id: str) -> Path:
            asset = asset_by_id[asset_id]
            target = job_dir / asset_id / Path(asset["original_name"]).name
            return store.local_path(asset["object_path"], target) if asset["object_path"].startswith("r2://") else Path(asset["object_path"])

        def progress(agent: str, state: str, value: float, detail: str) -> None:
            try:
                write({"progress": min(0.99, value), "detail": f"{agent}: {detail}", "heartbeat_at": utcnow()})
            except Exception:  # a missed heartbeat must not abort the analysis
                log.warning("progress write failed for %s", job["id"], exc_info=True)

        paths = {asset_id: local(asset_id) for asset_id in [*source_ids, revision_id, *( [baseline_id] if baseline_id else [])]}
        from product.guard import heavy_job_guard
        with heavy_job_guard().run(f"worker:{job['id']}", lambda waited: progress("Worker", "WAITING", 0.0, "Waiting for the machine")):
            run = CutGuardCoordinator(embedder=embedder).analyze(
                [paths[asset_id] for asset_id in source_ids], paths[revision_id], requirements,
                read_frames, progress, bool(payload.get("external_vision_consent", False)),
                baseline_path=paths[baseline_id] if baseline_id else None,
            )
        # Record which saved file each worker path was, so the app can point
        # restored evidence at its own copy of the same file.
        media = {str(path): asset_id for asset_id, path in paths.items()}
        write({"status": "COMPLETE", "progress": 1, "detail": "Verification complete", "heartbeat_at": utcnow(),
               "payload_json": {**payload, "media": media},
               "result_json": [item.model_dump(mode="json") for item in run.results]})
        log.info("job %s complete (attempt %s)", job["id"], attempt)
    except Exception as exc:
        permanent = isinstance(exc, PermanentJobError)
        log.warning("job %s attempt %s failed (%s): %s", job["id"], attempt, "permanent" if permanent else "will retry", exc)
        try:
            client.rpc("finish_failed_verification_run", {"run_id": job["id"], "expected_attempt": attempt,
                                                           "error_text": str(exc), "permanent": permanent}).execute()
        except Exception:
            # If even this write fails, the lease expiry will restart or fail the job.
            log.error("could not record failure for %s", job["id"], exc_info=True)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
    return True


def purge_expired_media(client, store=None) -> int:
    """Delete expired media and its records, one asset at a time.

    A revision row points at its EDIT asset with ON DELETE RESTRICT, so the
    revision rows are removed first (their runs keep their results; the run's
    revision_id becomes NULL).  A failure on one asset is logged and skipped;
    it is retried on the next sweep and never stops the worker.
    """
    try:
        expired = client.table("assets").select("id,object_path").lte("expires_at", utcnow()).execute().data or []
        store = store or configured_object_store(config.STORAGE / "private_media")
    except Exception:
        log.warning("expired-media sweep could not start", exc_info=True)
        return 0
    removed = 0
    for asset in expired:
        try:
            try:
                store.delete(asset["object_path"])
            except Exception:
                # The R2 lifecycle rule may already have deleted the bytes.
                log.info("object for asset %s already gone or not deletable", asset["id"])
            client.table("revisions").delete().eq("asset_id", asset["id"]).execute()
            client.table("assets").delete().eq("id", asset["id"]).execute()
            removed += 1
        except Exception:
            log.warning("could not purge expired asset %s; will retry next sweep", asset["id"], exc_info=True)
    return removed


def load_visual_model():
    """Fail fast: a worker without CLIP would silently send every visual check to review."""
    from video_engine.visual_embeddings import ClipRetriever, ModelUnavailable
    try:
        return ClipRetriever()
    except ModelUnavailable as exc:
        if os.getenv("CUTGUARD_ALLOW_NO_CLIP") == "1":
            log.error("%s Continuing because CUTGUARD_ALLOW_NO_CLIP=1.", exc)
            return None
        raise SystemExit(f"Refusing to start: {exc} Rebuild the image (see Dockerfile) or set CUTGUARD_ALLOW_NO_CLIP=1.")


def main(client=None, iterations: int | None = None, sleep=time.sleep) -> None:
    delay = max(1, int(os.getenv("CUTGUARD_WORKER_POLL_SECONDS", "5")))
    client = client or service_client()
    embedder = load_visual_model()
    last_cleanup = 0.0
    loops = 0
    while iterations is None or loops < iterations:
        loops += 1
        if time.time() - last_cleanup >= 3600:
            # Mark the attempt first: a sweep that keeps failing is retried
            # hourly, never on every loop, so it cannot starve creator jobs.
            last_cleanup = time.time()
            try:
                log.info("expired-media sweep removed %s asset(s)", purge_expired_media(client))
            except Exception:
                log.exception("expired-media sweep failed; will retry in an hour")
        try:
            if not process_one_job(client, embedder):
                sleep(delay)
        except Exception:
            # e.g. a network blip while claiming: wait and keep serving.
            log.exception("worker loop error; continuing")
            sleep(delay)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    main()
