"""Run the real CutGuard pipeline (CLIP + OCR) on real footage and grade it.

    python evaluation/product_eval.py cafe_campaign|cafe_shots
"""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
from agents.coordinator import CutGuardCoordinator
from evaluation.recovery_eval import GT, requirements, short, grade
from schemas import EvidenceRole
from video_engine.ocr import read_frames

lib = sys.argv[1]
t0 = time.time()
run = CutGuardCoordinator().analyze([Path(os.path.expanduser(f)) for f in GT["libraries"][lib]], Path(GT["reel"]), requirements(), read_frames)
truth = {r["id"]: r for r in GT["requirements"]}
print(f"{lib}: {time.time() - t0:.0f}s")
for r in run.results:
    spec = truth[r.requirement_id]
    cands = [e for e in r.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE]
    top = (short(cands[0].source_video_path), cands[0].interval_start, cands[0].interval_end) if cands else None
    g = grade(top, spec["truth"][lib]) if r.status.value != "PASS" else "n/a (in reel)"
    state = ("checked" if cands[0].validated else "needs confirmation") if cands else ""
    reel_ok = (r.status.value == "PASS") == spec["in_reel"]
    print(f"{r.requirement_id} {spec['description'][:36]:36s} reel={r.status.value:12s}{'' if reel_ok else ' <-- reel verdict wrong'}"
          f" | suggested={(f'{top[0]} {top[1]:.1f}-{top[2]:.1f}s' if top else 'none'):24s} {state:18s} {g}")
