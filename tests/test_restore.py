"""Reopening a campaign brings back the approved checklist, results, evidence and fixed reel."""
from __future__ import annotations

from product.restore import latest_state, media_payload
from product.store import ProductStore
from schemas import EvidenceRole, FrameEvidence, Finding, Requirement, RequirementType as T, Status, VerificationResult


def req(rid="R1"):
    return Requirement(id=rid, type=T.ACTIVITY, description="Cooking", source_page=1, source_quote="q", verification_method="clip", approved=True)


def res(rid="R1", status=Status.NEEDS_REVIEW, clip="/old/machine/raw.mov"):
    return VerificationResult(requirement_id=rid, expected="cooking", status=status, finding=Finding.NOT_DETECTED, actual="", reason="",
                              method="", recommendation="", evidence=[FrameEvidence(timestamp=1.0, source_video_path=clip, role=EvidenceRole.RECOVERY_CANDIDATE,
                                                                                    interval_start=1.0, interval_end=2.0)])


def test_runs_round_trip_through_the_store_and_restore_newest_check_and_repair(tmp_path):
    store = ProductStore(tmp_path / "beta.db")
    store.initialize()
    code = store.create_invite("a@b.co")
    owner = store.accept_invite("a@b.co", code, "a long password 123")
    campaign = store.create_campaign(owner, "Cafe")
    payload = {"requirements": [req().model_dump(mode="json")], "media": media_payload({"/old/machine/raw.mov": "asset-raw"}, ["/old/machine/raw.mov"])}
    old = store.start_job(owner, campaign, payload={"requirements": []})                       # saved before checklists were stored
    store.update_job(old, "COMPLETE", 1.0, "done", [res().model_dump(mode="json")])
    check = store.start_job(owner, campaign, payload=payload)
    store.update_job(check, "COMPLETE", 1.0, "done", [res().model_dump(mode="json")])
    fix = store.start_job(owner, campaign, mode="REPAIR_RECHECK", payload={**payload, "repair_asset_id": "asset-fixed"})
    store.update_job(fix, "COMPLETE", 1.0, "done", [res(status=Status.PASS).model_dump(mode="json")])
    runs = store.runs_for(owner, campaign)
    assert [r["id"] for r in runs] == [fix, check, old]
    state = latest_state(runs, {"asset-raw": "/new/cache/raw.mov", "asset-fixed": "/new/cache/fixed.mp4"})
    assert [q.id for q in state["check"]["requirements"]] == ["R1"]
    assert state["check"]["results"][0].evidence[0].source_video_path == "/new/cache/raw.mov"   # evidence follows the file
    assert state["repair"]["path"] == "/new/cache/fixed.mp4" and state["repair"]["results"][0].status == Status.PASS
    # another creator cannot see these runs
    other_code = store.create_invite("c@d.co")
    other = store.accept_invite("c@d.co", other_code, "another long password 1")
    assert store.runs_for(other, campaign) == [] and store.job_for(other, check) is None
    assert store.job_for(owner, check)["status"] == "COMPLETE"


def test_repair_from_before_the_latest_check_is_not_restored_and_pending_jobs_are_resumed():
    payload = {"requirements": [req().model_dump(mode="json")]}
    runs = [  # newest first
        {"id": "q", "mode": "BRAND_COMPLIANCE", "status": "QUEUED", "payload_json": payload, "result_json": None},
        {"id": "c", "mode": "BRAND_COMPLIANCE", "status": "COMPLETE", "payload_json": payload, "result_json": [res().model_dump(mode="json")]},
        {"id": "r", "mode": "REPAIR_RECHECK", "status": "COMPLETE", "payload_json": {**payload, "repair_asset_id": "f"}, "result_json": [res().model_dump(mode="json")]},
    ]
    state = latest_state(runs, {"f": "/x/fixed.mp4"})
    assert state["pending_job_id"] == "q" and "check" in state and "repair" not in state
    assert latest_state([{"id": "x", "mode": "BRAND_COMPLIANCE", "status": "FAILED", "payload_json": payload, "result_json": None}], {}) == {}
