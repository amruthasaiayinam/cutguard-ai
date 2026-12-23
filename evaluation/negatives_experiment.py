"""Reproduces the negative-description experiment (16 Dec 2026): python evaluation/negatives_experiment.py LO HI
Prints, per item and reel, the item rank among related generic labels (text similarity in [LO, HI)) after
z-score calibration.  See docs/EVALUATION.md for the outcome (no separation)."""
import os, sys, json, numpy as np
sys.path.insert(0, os.getcwd())
from pathlib import Path
from evaluation.multi_eval import load, folder_campaigns
from evaluation.recovery_eval import requirements, GT
import verification_engine.retrieval as R
from evaluation.background_vocabulary import vectors as bg_vectors
from video_engine.visual_embeddings import ClipRetriever
m = ClipRetriever()
names, B = bg_vectors(m, R.VISUAL_TEMPLATES, Path(os.path.expanduser("~/appcache")))
camps = {name: (reqs, {k: v["in_reel"] for k, v in truth.items()}) for name, _, _, reqs, truth in folder_campaigns()}
camps["cafe"] = (requirements("parsed"), {r["id"]: r["in_reel"] for r in GT["requirements"]})
reels = {"patisserie-collab": "patisserie-collab_reel", "bakery-collab": "bakery-collab_reel", "cafe": "reel"}
LO, HI = float(sys.argv[1]), float(sys.argv[2])
if "--syn" in sys.argv:
    for c, (reqs, _) in camps.items():
        V = R.concept_vectors(m, reqs)
        for q in reqs:
            if q.id in V and q.type in R.SEMANTIC:
                sim = B @ V[q.id]; top = np.argsort(-sim)[:6]
                print(f"{q.description[:40]:40s}", ", ".join(f"{names[i]}:{sim[i]:.2f}" for i in top))
    sys.exit()
rows = []
for c, (reqs, present) in camps.items():
    V = R.concept_vectors(m, reqs); ids = [i for i in V if next(q for q in reqs if q.id == i).type in R.SEMANTIC]
    for rname, cache in reels.items():
        rf, re_ = load(cache)
        S = re_ @ np.stack([V[i] for i in ids], 1); N = re_ @ B.T
        for k, rid in enumerate(ids):
            syn = (B @ V[rid]) >= HI
            neg = np.where(syn[None, :], -1, N).max(1); negi = np.where(syn[None, :], -1, N).argmax(1)
            own = S.argmax(1) == k
            cand = [i for i in range(len(rf)) if own[i] and S[i, k] >= 0.26]
            if not cand: continue
            j = max(cand, key=lambda i: S[i, k])
            label = ("TRUE" if present.get(rid) else "absent") if rname == c else "CROSS"
            ZS = (S - S.mean(0)) / S.std(0); ZN = (N - N.mean(0)) / N.std(0)
            good = [i for i in cand if S[i, k] >= 0.28] or [j]
            rel = (B @ V[rid] >= LO) & (B @ V[rid] < HI)
            zr = [(ZN[i][rel] > ZS[i, k]).sum() for i in good]
            jj = good[int(np.argmin(zr))]
            above = [f"{names[x]}:{ZN[jj, x]:.1f}" for x in np.argsort(-np.where(rel, ZN[jj], -9))[:3]] + [f"n={int(rel.sum())}"]
            rows.append((label, c[:6], rname[:6], rid, S[jj, k], int(min(zr)), round(float(ZS[jj, k]), 2), above))
for r in sorted(rows, key=lambda r: (r[0], r[5])):
    print(f"{r[0]:6s} {r[1]:6s} on {r[2]:6s} {r[3]} raw {r[4]:.3f}  z-rank {r[5]:4d}  item z {r[6]:5.2f}  above: {r[7]}")
