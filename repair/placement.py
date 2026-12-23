"""Suggest where a missing shot should go in the finished reel.

Rule (generic, explainable):
* Opening requirements go at the very start.
* Otherwise, keep the brand guide's order: put the missing shot just before
  the next requirement (in guide order) that the reel already shows, or just
  after the previous one if nothing later is shown, or at the end.
* Snap to the nearest shot change within one second, so a clip is never
  dropped into the middle of a moving shot when a natural cut is close by.
"""
from __future__ import annotations

from dataclasses import dataclass

from schemas import EvidenceRole, Finding, Requirement, RequirementType, Status, VerificationResult


@dataclass
class Suggestion:
    at: float
    reason: str


def shot_changes(frames: list[dict], threshold: float = 0.35, structure: float = 0.6) -> list[float]:
    """Timestamps where the picture really cuts to a different shot.

    A cut changes both the colours (HSV histogram distance > ``threshold``)
    and the layout of the picture (low correlation of a small, normalised
    greyscale thumbnail).  Hand-held motion, steam or a moving hand changes the
    colours a little but keeps the layout, so it no longer counts as a cut.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    cuts, previous = [], None
    for frame in sorted(frames, key=lambda f: f["timestamp"]):
        image = cv2.imread(frame["path"])
        if image is None:
            continue
        hsv = cv2.cvtColor(cv2.resize(image, (160, 284)), cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        grey = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (32, 57)).astype(np.float32)
        grey = (grey - grey.mean()) / (grey.std() + 1e-6)
        if previous is not None:
            colour = cv2.compareHist(previous[0], hist, cv2.HISTCMP_BHATTACHARYYA)
            layout = 1.0 - float(np.mean(previous[1] * grey))
            if colour > threshold and layout > structure:
                cuts.append(round(frame["timestamp"], 2))
        previous = (hist, grey)
    return cuts


def exact_cuts(video_path, cuts: list[float], step: float = 0.2) -> list[float]:
    """Move each sampled cut to the exact frame where the new shot starts.

    ``shot_changes`` works on frames sampled every ``step`` seconds, so it knows a cut
    only as "somewhere between the previous sample and this one".  Placing a clip at
    the sampled time would show a fraction of a second of the new shot first (a
    visible flash).  Here the frames in that gap are decoded and the cut goes where
    the picture changes most.  Falls back to the sampled time if the video cannot be read.
    """
    try:
        import cv2
    except ImportError:
        return cuts
    if not cuts:
        return cuts
    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    if not cap.isOpened() or not (1 <= fps <= 240):
        cap.release()
        return cuts
    def signature(image):
        hsv = cv2.cvtColor(cv2.resize(image, (90, 160)), cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        return hist
    out = []
    for c in cuts:
        first = max(0, int(round((c - step) * fps)) - 1)
        last = int(round(c * fps)) + 1
        cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        best, best_at, previous = -1.0, c, None
        for index in range(first, last + 1):
            ok, image = cap.read()
            if not ok:
                break
            sig = signature(image)
            if previous is not None:
                change = cv2.compareHist(previous, sig, cv2.HISTCMP_BHATTACHARYYA)
                if change > best:
                    best, best_at = change, index / fps
            previous = sig
        out.append(round(best_at, 3) if best >= 0 else c)
    cap.release()
    return sorted(set(out))


def _span(result: VerificationResult) -> tuple[float, float] | None:
    reel = [e for e in result.evidence if e.role == EvidenceRole.REEL]
    starts = [e.interval_start for e in reel if e.interval_start is not None]
    ends = [e.interval_end for e in reel if e.interval_end is not None]
    if starts and ends:
        return min(starts), max(ends)
    times = [e.timestamp for e in reel]
    return (min(times), max(times)) if times else None


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def suggest(missing: Requirement, requirements: list[Requirement], results: dict[str, VerificationResult],
            reel_duration: float, cuts: list[float] | None = None) -> Suggestion:
    if missing.type == RequirementType.OPENING:
        return Suggestion(0.0, "at the start, because the brand wants it in the opening")
    order = [r.id for r in requirements]
    position = order.index(missing.id) if missing.id in order else len(order)
    shown = [(i, r, _span(results[r.id])) for i, r in enumerate(requirements)
             if r.id in results and (results[r.id].status == Status.PASS or results[r.id].finding == Finding.LIKELY)
             and _span(results[r.id]) is not None
             and r.type in (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING, RequirementType.TEXT)]
    # The brand's opening shot stays first: never insert in front of it.
    opening_end = max((span[1] for i, r, span in shown if r.type == RequirementType.OPENING), default=0.0)
    later = [(span[0], r) for i, r, span in shown if i > position and r.type != RequirementType.OPENING and span[0] >= opening_end]
    earlier = [(span[1], r) for i, r, span in shown if i < position]
    if later:
        at, anchor = min(later, key=lambda x: x[0])
        reason = f"just before “{anchor.description}”, following the brand guide's order"
    elif earlier:
        at, anchor = max(earlier, key=lambda x: x[0])
        reason = f"just after “{anchor.description}”, following the brand guide's order"
    else:
        at, reason = reel_duration, "at the end of your reel"
    at = min(max(at, opening_end, 0.0), reel_duration)
    if cuts and 0 < at < reel_duration:
        nearby = [c for c in cuts if abs(c - at) <= 1.0 and c >= opening_end]
        if nearby:
            at = min(nearby, key=lambda c: abs(c - at))
    return Suggestion(round(at, 2), f"{reason} (at {_clock(at)})")
