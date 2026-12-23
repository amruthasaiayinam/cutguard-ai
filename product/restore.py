"""Bring a campaign back as the creator left it.

Every check is saved as a run whose payload holds the approved checklist and
which saved file each clip path came from.  Reopening the campaign loads the
newest completed check (and the newest fixed-reel re-check made after it), and
re-points evidence at wherever those same files were restored to on this
machine.  Older runs saved without a checklist cannot be shown faithfully, so
they are skipped rather than guessed.
"""
from __future__ import annotations

from typing import Any

from schemas import Requirement, VerificationResult

CHECK_MODES = ("BRAND_COMPLIANCE", "CONTINUITY")
REPAIR_MODE = "REPAIR_RECHECK"


def media_payload(asset_id_by_path: dict[str, str], paths: list[str]) -> dict[str, str]:
    """Path -> saved asset id for the files a run used (only saved ones)."""
    return {str(p): asset_id_by_path[str(p)] for p in paths if p and asset_id_by_path.get(str(p))}


def _remap(results: list[VerificationResult], media: dict[str, str], path_by_asset: dict[str, str]) -> None:
    for r in results:
        for e in r.evidence:
            if e.source_video_path and e.source_video_path in media:
                e.source_video_path = path_by_asset.get(media[e.source_video_path], e.source_video_path)


def _parse(run: dict[str, Any], path_by_asset: dict[str, str]) -> tuple[list[Requirement], list[VerificationResult]] | None:
    payload = run.get("payload_json") or {}
    if run.get("status") != "COMPLETE" or not payload.get("requirements") or not run.get("result_json"):
        return None
    try:
        reqs = [Requirement.model_validate(x) for x in payload["requirements"]]
        results = [VerificationResult.model_validate(x) for x in run["result_json"]]
    except Exception:
        return None
    _remap(results, payload.get("media") or {}, path_by_asset)
    return reqs, results


def latest_state(runs: list[dict[str, Any]], path_by_asset: dict[str, str]) -> dict[str, Any]:
    """From newest-first runs: the last check, a later repair re-check, and any check still in progress."""
    state: dict[str, Any] = {}
    for run in runs:
        mode = run.get("mode") or "BRAND_COMPLIANCE"
        if mode in CHECK_MODES and run.get("status") in ("QUEUED", "RUNNING") and "pending_job_id" not in state and "check" not in state:
            state["pending_job_id"] = run["id"]
            continue
        if mode == REPAIR_MODE and "check" not in state and "repair" not in state:
            parsed = _parse(run, path_by_asset)
            asset = (run.get("payload_json") or {}).get("repair_asset_id")
            if parsed and asset in path_by_asset:
                state["repair"] = {"results": parsed[1], "path": path_by_asset[asset]}
            continue
        if mode in CHECK_MODES and "check" not in state:
            parsed = _parse(run, path_by_asset)
            if parsed:
                state["check"] = {"requirements": parsed[0], "results": parsed[1], "continuity": mode == "CONTINUITY"}
                break
    return state
