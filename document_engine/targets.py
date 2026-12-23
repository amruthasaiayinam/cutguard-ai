"""Keep each checklist item's visual phrase consistent with its own guide wording.

Two generic problems seen with real guides:

* The extraction model can cross the visual phrases of two items ("Show iced
  matcha…" got "coffee being dispensed" and vice versa).  ``repair_targets``
  swaps a crossed pair back, or falls back to the item's own wording.
* Guide sentences are instructions ("Show …", "Include a clear close-up of …",
  "within the first 3 seconds").  ``visual_phrase`` keeps only what should be
  visible, which is what an image-text model can compare against a frame.
"""
from __future__ import annotations

import re

from schemas import Requirement, RequirementType

VISUAL_TYPES = (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING)
_STOP = set("the a an and or of to in on for with its it this that is are be being been as at by from into your you our "
            "show shows include includes feature display capture film highlight clear clearly close up must should "
            "final reel video post required moment moments within first seconds".split())

_LEAD = re.compile(r"^\s*(please\s+)?((make sure|be sure|ensure)( to| that)?\s+|(you|creators?)\s+(must|should)\s+|(must|should)\s+)?"
                   r"(show|include|feature|display|capture|film|highlight|add|present|showcase|depict|use)\s+", re.I)
_FILLER = re.compile(r"\b(clearly|clear|prominently|visibly|visible|beautifully|nicely|always)\b", re.I)
_TIMING = re.compile(r"\b(within|in|during)\s+the\s+(first|last|opening|final)\s+\d+(\.\d+)?\s*(s|sec|secs|seconds?)\b"
                     r"|\b(at|near)\s+the\s+(start|beginning|end)\b|\bof\s+the\s+(video|reel|post|clip)\b", re.I)


def visual_phrase(text: str) -> str:
    """'Include a clear close-up of the finished plated waffle.' -> 'a close-up of the finished plated waffle'."""
    out = _LEAD.sub("", text or "")
    out = _TIMING.sub("", out)
    out = _FILLER.sub("", out)
    out = re.sub(r"\s+([,.;:])", r"\1", re.sub(r"\s{2,}", " ", out)).strip(" .,;:")
    return out or (text or "").strip()


def _stem(word: str) -> str:
    """cutting/cut/cuts -> cut, strawberries/strawberry -> strawberr(y), mixed/mixing -> mix."""
    w = re.sub(r"ies$", "y", word)
    for suffix in ("ing", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)]
            break
    if len(w) >= 4 and w[-1] == w[-2]:
        w = w[:-1]
    return w[:6]


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def repair_targets(requirements: list[Requirement]) -> list[Requirement]:
    """Return copies where every visual phrase belongs to the item it describes.

    The extraction model can cross or rotate phrases between items.  Phrases are
    re-assigned by word overlap with each item's own guide sentence (best
    matches first); an item left without a matching phrase uses its own wording.
    """
    items = [r.model_copy(deep=True) for r in requirements]
    visual = [r for r in items if r.type in VISUAL_TYPES and (r.target or "").strip()]
    if not visual:
        return items
    # The item's own description decides; the attached quote is only a fallback
    # (the model mismatches quotes too, e.g. several items quoting "Required in final Reel").
    own = [(_words(r.description) or _words(r.source_quote)) for r in visual]
    phrases = [r.target for r in visual]
    def fit(i: int, j: int) -> float:   # cosine overlap: favours the closest, most specific match
        words = _words(phrases[j])
        return len(words & own[i]) / (len(words) * len(own[i])) ** 0.5 if words and own[i] else 0.0
    pairs = sorted(((fit(i, j), i == j, i, j) for i in range(len(visual)) for j in range(len(phrases))), reverse=True)
    chosen: dict[int, int] = {}
    used: set[int] = set()
    for score, _, i, j in pairs:
        if score > 0 and i not in chosen and j not in used:
            chosen[i] = j
            used.add(j)
    for i, r in enumerate(visual):
        new = phrases[chosen[i]] if i in chosen else visual_phrase(r.description)
        if new != r.target:
            r.target = new
            r.parameters = {**r.parameters, "target_repaired": True}
    return items
