"""Retrieval accuracy on every labelled campaign at once (regression harness).

    python evaluation/multi_eval.py cache      # sample frames + CLIP embeddings once per campaign
    python evaluation/multi_eval.py            # grade the product's retrieval (verification_engine.retrieval)

Campaigns: the cafe set (evaluation/cafe_ground_truth.json, both clip libraries) and
every data/<campaign>/ folder that has eval/requirements.json (the checklist as the
app parsed the guide) and truth_by_id.json (hand labels, written before evaluation).
Nothing campaign-specific lives in the product code; this file only grades it.
"""
import json, os, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, os.getcwd())
from schemas import Requirement

CACHE = Path(os.path.expanduser("~/evalcache"))


def folder_campaigns():
    for d in sorted(Path("data").iterdir()):
        if (d / "eval" / "requirements.json").exists() and (d / "truth_by_id.json").exists():
            reel = next(p for p in d.iterdir() if p.suffix.lower() in (".mp4", ".mov"))
            clips = sorted(p for p in (d / "raw-clips").iterdir() if p.suffix.lower() in (".mp4", ".mov"))
            reqs = [Requirement(**{**r, "approved": True}) for r in json.loads((d / "eval" / "requirements.json").read_text())["requirements"]]
            yield d.name, reel, clips, reqs, json.loads((d / "truth_by_id.json").read_text())


def cache():
    from agents.video_analysis_agent import VideoAnalysisAgent
    from video_engine.visual_embeddings import ClipRetriever
    agent, model = VideoAnalysisAgent(), ClipRetriever()
    for name, reel, clips, _, _ in folder_campaigns():
        for part, files in (("reel", [reel]), ("lib", clips)):
            frames = []
            for i, f in enumerate(files):
                frames += agent.analyze(f, "reel" if part == "reel" else f"raw_{i+1}").frames
            np.save(CACHE / f"{name}_{part}.npy", model.embeddings(frames))
            (CACHE / f"{name}_{part}.json").write_text(json.dumps(frames))
            print(name, part, len(frames), "frames")


def load(name):
    return json.loads((CACHE / f"{name}.json").read_text()), np.load(CACHE / f"{name}.npy")


def overlaps(cand, truth):
    if not cand:
        return False
    clip, a, b = cand
    return any(Path(clip).name == Path(c).name and min(b, e) - max(a, s) >= 0.5 * min(b - a, e - s) for c, s, e in truth)


def grade(method, model):
    rows, tally = [], {}
    def add(key):
        tally[key] = tally.get(key, 0) + 1
    # cafe set (existing labels; checklist as parsed from the real guide)
    from evaluation.recovery_eval import GT, requirements
    reqs = requirements("parsed")
    reel_frames, reel_emb = load("reel")
    for lib in GT["libraries"]:
        frames, emb = load(lib)
        out = method(model, reqs, reel_frames, reel_emb, frames, emb)
        for spec in GT["requirements"]:
            verdict, top, top3 = out[spec["id"]]
            truth = [(c, s, e) for c, s, e in spec["truth"][lib]]
            rec = ("correct" if overlaps(top, truth) else "wrong") if truth else ("correct-none" if not top else "wrong-extra")
            add(f"recovery {rec}"); add("recovery in top 3" if (any(overlaps(t, truth) for t in top3) if truth else not top3) else "recovery NOT in top 3")
            v = ""
            if lib == list(GT["libraries"])[0] and verdict != "OCR":   # the reel is the same for both libraries: grade it once
                v = ("pass-correct" if verdict.lower() == "pass" else "false-alarm") if spec["in_reel"] else ("FALSE-PASS" if verdict.lower() == "pass" else "missing-flagged")
                add(f"reel {v}")
            rows.append(("cafe/" + lib, spec["id"], spec["description"], verdict, top, f"{v} / {rec}"))
    # new campaigns
    for name, reel, clips, reqs, truth in folder_campaigns():
        reel_frames, reel_emb = load(f"{name}_reel")
        frames, emb = load(f"{name}_lib")
        out = method(model, reqs, reel_frames, reel_emb, frames, emb)
        for q in reqs:
            if q.id not in truth:
                continue
            verdict, top, top3 = out[q.id]
            t = truth[q.id]
            if verdict != "OCR":
                v = ("pass-correct" if verdict.lower() == "pass" else "false-alarm") if t["in_reel"] else ("FALSE-PASS" if verdict.lower() == "pass" else "missing-flagged")
                add(f"reel {v}")
            else:
                v = "ocr"
            if not t["in_reel"]:
                rec = "correct" if overlaps(top, t["recover"]) else ("none" if not top else "wrong")
                add(f"recovery {rec}"); add("recovery in top 3" if any(overlaps(x, t["recover"]) for x in top3) else "recovery NOT in top 3")
            else:
                rec = "-"
            rows.append((name, q.id, q.description, verdict, top, f"{v} / {rec}"))
    return rows, tally


if __name__ == "__main__":
    if sys.argv[1:] == ["cache"]:
        cache(); sys.exit(0)
    from video_engine.visual_embeddings import ClipRetriever
    from verification_engine.retrieval import evaluation_method
    from evaluation.recovery_eval import short
    rows, tally = grade(evaluation_method, ClipRetriever())
    for lib, rid, desc, verdict, top, g in rows:
        t = f"{short(top[0])} {top[1]:.1f}-{top[2]:.1f}" if top else "none"
        print(f"{lib:20s} {rid} {desc[:44]:44s} {verdict:12s} {t:26s} {g}")
    print("TOTAL:", dict(sorted(tally.items())))
