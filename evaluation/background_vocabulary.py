"""EVALUATION ONLY: a campaign-independent vocabulary of everyday things, tried as negative descriptions.

Result (16 Dec 2026, see docs/EVALUATION.md): with CLIP ViT-B/32, none of four generic rules built on
this vocabulary (raw scores, z-score rank, related-label rank, word ablation) separated the cross-campaign
false passes from real matches, so the product does NOT use it.  Kept so the experiment can be reproduced
(evaluation/negatives_experiment.py).  What follows describes the idea that was tested.


CLIP ranks the checklist items against each other.  When a reel shows *none* of
them, the closest item still wins its frames, so "teddy-bear dessert" could pass
on a dessert cup and "milk poured into iced coffee" on an espresso machine.  The
fix is to also ask: is this frame explained much better by a plain, generic
description of what is on screen?

The vocabulary is not chosen by CutGuard: it is the union of the ImageNet-1k
and COCO category names that ship with torchvision (1,000 + 80 everyday objects,
foods, places and scenes), so it carries no knowledge of any campaign.  Labels
that mean (almost) the same as the item itself ("couch" for "blue sofa",
"espresso maker" for "coffee machine") are excluded per item, so an item is never
contradicted by a synonym of itself.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np


def labels() -> list[str]:
    """ImageNet-1k + COCO category names (torchvision metadata, offline).  Empty if unavailable."""
    try:
        from torchvision.models import ResNet50_Weights
        from torchvision.models.detection import FasterRCNN_ResNet50_FPN_Weights
    except Exception:
        return []
    names = list(ResNet50_Weights.IMAGENET1K_V1.meta["categories"])
    names += [c for c in FasterRCNN_ResNet50_FPN_Weights.COCO_V1.meta["categories"] if c not in ("__background__", "N/A")]
    seen, out = set(), []
    for n in names:
        key = n.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def vectors(model, templates: tuple[str, ...], cache_dir: Path) -> tuple[list[str], np.ndarray]:
    """Unit text vectors for every label (prompt-template ensemble, as for checklist items), cached on disk."""
    names = labels()
    if not names:
        return [], np.zeros((0, 0), dtype=np.float32)
    key = hashlib.sha1(("|".join(names) + "#" + "|".join(templates) + "#" + str(__import__("config").CLIP_MODEL_ID)).encode()).hexdigest()[:16]
    path = Path(cache_dir) / f"background_{key}.npy"
    if path.exists():
        return names, np.load(path)
    rows = []
    for name in names:
        article = "an" if name[0] in "aeiou" else "a"
        v = model.texts([t.format(f"{article} {name}") for t in templates]).mean(axis=0)
        rows.append(v / np.linalg.norm(v))
    matrix = np.stack(rows).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, matrix)
    return names, matrix
