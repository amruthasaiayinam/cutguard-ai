"""Does the consent-gated vision check fix what CLIP gets wrong?  Real footage, real model.

    prepare  (any machine with the frame cache)  -> outputs/vision_eval/cases.json + stills
    ask      (a machine that can reach OpenAI)   -> outputs/vision_eval/answers.json
    grade    (anywhere)                          -> before/after tables

Only the stills listed in cases.json are sent, through the same
``video_engine.vision_reasoner.validate_sequence`` the app uses.
"""
import json, os, shutil, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
OUT = Path("outputs/vision_eval")


def prepare():
    import numpy as np
    from agents.video_analysis_agent import VideoAnalysisAgent
    from evaluation.recovery_eval import GT, requirements, short, CACHE
    from repair.placement import shot_changes
    from verification_engine.retrieval import (Pool, RetrievalRules, SEMANTIC, assign, concept_vectors, frames_in, reel_moments,
                                               reel_result, score, sibling_rivals, to_evidence, vision_text)
    from video_engine.visual_embeddings import ClipRetriever
    (OUT / "stills").mkdir(parents=True, exist_ok=True)
    model, rules, cases = ClipRetriever(), RetrievalRules(), []

    def still(path):
        import hashlib
        target = OUT / "stills" / f"{hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]}.jpg"
        if not target.exists():
            shutil.copyfile(path, target)
        return str(target)

    reel_frames = json.load(open(CACHE / "reel.json")); reel_emb = np.load(CACHE / "reel.npy")
    fixed_path = Path(os.path.expanduser("~/e2e/out/revision_eab9b70c25a48525_fixed.mp4"))
    fixed_frames = VideoAnalysisAgent().analyze(fixed_path, "reel").frames
    fixed_emb = model.embeddings(fixed_frames)
    for variant in ("parsed", "titles"):
        reqs = requirements(variant); vec = concept_vectors(model, reqs)
        # recovery stress test: top-3 candidates per requirement and library
        for lib in GT["libraries"]:
            frames = json.load(open(CACHE / f"{lib}.json")); emb = np.load(CACHE / f"{lib}.npy")
            allf = [dict(f, source_video_path="reel") for f in reel_frames] + frames
            by = {}
            for f in allf: by.setdefault(f["source_video_path"], []).append(f)
            pool = Pool(allf, np.vstack([reel_emb, emb]), {c: shot_changes(fs) for c, fs in by.items()})
            raw_idx = list(range(len(reel_frames), len(allf)))
            sc = score(pool.embeddings, vec, rules, reqs)
            assigned = assign(reqs, pool, sc, raw_idx, rules)
            for q in reqs:
                if q.type not in SEMANTIC:
                    continue
                for e in to_evidence(assigned.get(q.id, []), pool, raw_idx, rules, scores=sc, rid=q.id):
                    cases.append({"kind": "recovery", "variant": variant, "library": lib, "req": q.id, "text": vision_text(q, sibling_rivals(q, reqs, sc, rules)),
                                  "clip": short(e.source_video_path), "start": e.interval_start, "end": e.interval_end,
                                  "stills": [still(p) for p in frames_in(pool, raw_idx, e.source_video_path, e.interval_start, e.interval_end, 3)]})
        # reel verdicts: the moments a closer look would examine
        for reel, rf, re_ in (("original", reel_frames, reel_emb), ("fixed", fixed_frames, fixed_emb)):
            clip = rf[0]["source_video_path"]
            pool = Pool(rf, re_, {clip: shot_changes(rf)}); idx = list(range(len(rf)))
            sc = score(pool.embeddings, vec, rules, reqs)
            for q in reqs:
                if q.type not in SEMANTIC:
                    continue
                clip_verdict = reel_result(q, pool, sc, idx, rules, reqs)
                for run in reel_moments(q, pool, sc, idx, rules, limit=2):
                    cases.append({"kind": "reel", "variant": variant, "reel": reel, "req": q.id, "text": vision_text(q, sibling_rivals(q, reqs, sc, rules)),
                                  "clip_status": clip_verdict.status.value, "clip_actual": clip_verdict.actual,
                                  "start": run.start, "end": run.end,
                                  "stills": [still(p) for p in frames_in(pool, idx, clip, run.start, run.end, 3)]})
    (OUT / "cases.json").write_text(json.dumps(cases, indent=1, ensure_ascii=False))
    unique = {(c["text"], tuple(c["stills"])) for c in cases}
    print(f"{len(cases)} cases, {len(unique)} distinct vision questions, {len({s for c in cases for s in c['stills']})} stills")


def ask():
    from video_engine.vision_reasoner import validate_sequence
    cases = json.loads((OUT / "cases.json").read_text())
    path = OUT / "answers.json"
    answers = json.loads(path.read_text()) if path.exists() else {}
    for c in cases:
        key = c["text"] + "|" + "|".join(c["stills"])
        if key in answers or not c["stills"]:
            continue
        verdict, why = validate_sequence(c["text"], c["stills"])
        answers[key] = {"verdict": verdict, "reason": why}
        path.write_text(json.dumps(answers, indent=1, ensure_ascii=False))
        print(f"{verdict:6s} {c['text'][:50]:50s} {why[:90]}")
    print(f"done: {len(answers)} answers")


def grade():
    from evaluation.recovery_eval import GT, grade as grade_pick
    cases = json.loads((OUT / "cases.json").read_text())
    answers = json.loads((OUT / "answers.json").read_text())
    ans = lambda c: answers.get(c["text"] + "|" + "|".join(c["stills"]), {"verdict": "missing", "reason": ""})
    names = {r["id"]: r["description"] for r in GT["requirements"]}
    for variant in ("parsed", "titles"):
        print(f"\n=== {variant}: recovery (search even for items already in the reel)")
        tally = {"clip": {}, "vision": {}}
        for lib in GT["libraries"]:
            for rid in names:
                cs = [c for c in cases if c["kind"] == "recovery" and c["variant"] == variant and c["library"] == lib and c["req"] == rid]
                truth = next(r for r in GT["requirements"] if r["id"] == rid)["truth"][lib]
                if next(r for r in GT["requirements"] if r["id"] == rid)["type"] == "text_presence":
                    continue
                clip_pick = (cs[0]["clip"], cs[0]["start"], cs[0]["end"]) if cs else None
                kept = [c for c in cs if ans(c)["verdict"] != "no"]
                vis_pick = (kept[0]["clip"], kept[0]["start"], kept[0]["end"]) if kept else None
                g1, g2 = grade_pick(clip_pick, truth), grade_pick(vis_pick, truth)
                tally["clip"][g1] = tally["clip"].get(g1, 0) + 1; tally["vision"][g2] = tally["vision"].get(g2, 0) + 1
                verdicts = " ".join(f"{c['clip']}@{c['start']:.1f}:{ans(c)['verdict']}" for c in cs)
                print(f"{lib:13s} {names[rid][:38]:38s} CLIP {g1:12s} -> with vision {g2:12s} [{verdicts}]")
        print("TOTAL CLIP only:", tally["clip"], " | with vision:", tally["vision"])
        print(f"=== {variant}: reel verdicts and locations")
        for reel in ("original", "fixed"):
            truth = GT["reel_truth"][reel]
            for rid in truth:
                cs = [c for c in cases if c["kind"] == "reel" and c["variant"] == variant and c["reel"] == reel and c["req"] == rid]
                present = bool(truth[rid])
                inside = lambda s, e: any(min(e, b) - max(s, a) > 0 for a, b in truth[rid])
                clip_status = cs[0]["clip_status"] if cs else "NEEDS_REVIEW"
                clip_loc = cs[0]["clip_actual"] if cs else ""
                yes = next((c for c in cs if ans(c)["verdict"] == "yes"), None)
                if yes:
                    vis = ("PASS", yes["start"])
                elif cs and all(ans(c)["verdict"] == "no" for c in cs) and clip_status == "PASS":
                    vis = ("NEEDS_REVIEW", None)
                else:
                    vis = (clip_status, None)
                clip_ok = (clip_status == "PASS") == present
                vis_ok = (vis[0] == "PASS") == present and (vis[1] is None or inside(vis[1], vis[1] + 0.3))
                print(f"{reel:8s} {names[rid][:38]:38s} CLIP {clip_status:12s}{'ok ' if clip_ok else 'BAD'} {clip_loc[:40]:40s} "
                      f"-> vision {vis[0]:12s}{('@%.1f' % vis[1]) if vis[1] is not None else '':6s} {'ok' if vis_ok else 'BAD'}  "
                      "[" + " ".join("%.1f:%s" % (c["start"], ans(c)["verdict"]) for c in cs) + "]")


if __name__ == "__main__":
    {"prepare": prepare, "ask": ask, "grade": grade}[sys.argv[1]]()
