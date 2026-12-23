from __future__ import annotations
import json
from pathlib import Path
from schemas import Requirement, VerificationResult, Status

def evidence_timeline(results: list[VerificationResult]) -> list[dict]:
    """Flatten traceable frame evidence for a UI timeline or exported report."""
    points = []
    for result in results:
        for item in result.evidence:
            points.append({
                "requirement_id": result.requirement_id,
                "status": result.status.value,
                "timestamp": item.timestamp,
                "frame_path": item.path,
                "note": item.note,
                "score": item.score,
            })
    return sorted(points, key=lambda point: point["timestamp"])

def save_json(path: Path, requirements: list[Requirement], results: list[VerificationResult], metadata: dict) -> Path:
    path.write_text(json.dumps({"metadata":metadata,"requirements":[x.model_dump(mode="json") for x in requirements],"results":[x.model_dump(mode="json") for x in results],"evidence_timeline":evidence_timeline(results)}, indent=2)); return path

def delivery_status(results: list[VerificationResult]) -> str:
    if any(r.status == Status.FAIL for r in results): return "NOT READY FOR DELIVERY"
    if any(r.status == Status.NEEDS_REVIEW for r in results): return "HUMAN REVIEW REQUIRED"
    return "READY FOR DELIVERY"
