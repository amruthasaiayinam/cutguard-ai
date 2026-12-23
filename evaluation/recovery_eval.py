"""Measure recovery and reel-verification accuracy on the creator's real footage.

    python evaluation/recovery_eval.py [method]

Reads cached CLIP image embeddings (evaluation/embed_cache.py) and the hand
labels in cafe_ground_truth.json.  Reports, per requirement and clip set, the
top recovery suggestion versus the truth, plus the reel verdict.
"""
import json, os, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, os.getcwd())
from schemas import Requirement, RequirementType, EvidenceRole, Status
from video_engine.visual_embeddings import ClipRetriever

GT = json.loads(Path("evaluation/cafe_ground_truth.json").read_text())
CACHE = Path(os.path.expanduser("~/evalcache"))


def load(name):
    frames = json.loads((CACHE / f"{name}.json").read_text())
    return frames, np.load(CACHE / f"{name}.npy")


def requirements(variant: str | None = None):
    """variant 'parsed' (default): the checklist as CutGuard parsed the real guide; 'titles': bare titles only."""
    import os
    variant = variant or os.getenv("CUTGUARD_EVAL_VARIANT", "parsed")
    out = []
    for r in GT["requirements"]:
        src = r.get("parsed") if variant == "parsed" and r.get("parsed") else {"type": r["type"], "target": r.get("target") or r["description"], "parameters": r.get("parameters", {})}
        out.append(Requirement(id=r["id"], type=src["type"], description=r["description"], target=src["target"] or r["description"],
                               source_page=1, source_quote=r["description"], verification_method="eval",
                               parameters=src.get("parameters") or r.get("parameters", {}), approved=True))
    return out


def short(path):
    name = Path(path).name
    return GT["names"].get(name, name)


def grade(candidate, truth):
    """correct / wrong / missed / correct-none."""
    if candidate is None:
        return "correct-none" if not truth else "missed"
    clip, start, end = candidate
    for t_clip, t_start, t_end in truth:
        if clip == t_clip and min(end, t_end) - max(start, t_start) > 0:
            return "correct"
    return "wrong"


def evaluate(method):
    model = ClipRetriever()
    reqs = requirements()
    reel_frames, reel_emb = load("reel")
    rows, tally = [], {}
    for lib in GT["libraries"]:
        frames, emb = load(lib)
        out = method(model, reqs, reel_frames, reel_emb, frames, emb)
        for spec in GT["requirements"]:
            rid = spec["id"]
            verdict, cand, *more = out[rid]
            g = grade(cand, spec["truth"][lib])
            tally[g] = tally.get(g, 0) + 1
            if more:
                in_top3 = any(grade(c, spec["truth"][lib]) == "correct" for c in more[0]) if spec["truth"][lib] else not more[0]
                tally["right answer in top 3"] = tally.get("right answer in top 3", 0) + int(in_top3)
            rows.append((lib, rid, spec["description"], spec["in_reel"], verdict, cand, spec["truth"][lib], g))
    return rows, tally


def report(rows, tally, title):
    print(f"\n=== {title} ===")
    for lib, rid, desc, in_reel, verdict, cand, truth, g in rows:
        c = f"{cand[0]} {cand[1]:.1f}-{cand[2]:.1f}s" if cand else "none"
        t = "; ".join(f"{x[0]} {x[1]}-{x[2]}s" for x in truth) or "none"
        print(f"{lib:13s} {rid} {desc[:38]:38s} reel={'yes' if in_reel else 'no ':3s}->{verdict:12s} suggested={c:24s} truth={t:34s} {g.upper()}")
    print("TOTAL:", tally)


def current_method(model, reqs, reel_frames, reel_emb, frames, emb):
    """The algorithm as committed before this work (pre-accuracy-fixes)."""
    from verification_engine.semantic import (SEMANTIC_TYPES, EvidenceRules, contrast_prompts, distinct_rivals, find_recovery, prompt_for, verify_on_reel)
    out = {}
    for q in reqs:
        if q.type in SEMANTIC_TYPES:
            rivals = contrast_prompts(q, reqs)
            v = model.texts([prompt_for(q), *rivals])
            rv, rivals2 = distinct_rivals(v[0], v[1:] if rivals else None, rivals)
            verdict = verify_on_reel(q, reel_frames, reel_emb, v[0], rv, rivals2).status.value
        else:
            rivals = contrast_prompts(q, reqs)
            v = model.texts([f'a sign or on-screen caption with the words "{q.target}"', *rivals])
            rv, rivals2 = distinct_rivals(v[0], v[1:] if rivals else None, rivals)
            verdict = "OCR"
        found = find_recovery(q, frames, emb, v[0], rv, rivals2)
        top = (short(found[0].source_video_path), found[0].interval_start, found[0].interval_end) if found else None
        out[q.id] = (verdict, top)
    return out


METHODS = {"current": current_method}

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "current"
    if name == "new":
        from verification_engine.retrieval import evaluation_method
        METHODS["new"] = evaluation_method
    rows, tally = evaluate(METHODS[name])
    report(rows, tally, name)
