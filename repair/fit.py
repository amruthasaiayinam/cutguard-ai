"""Keep a fixed reel within the brand's maximum length, the way an editor would.

Inserting recovered footage makes the reel longer.  When that breaks the brand's
maximum duration, Smart Repair makes room in this order:

1. **Shave the ends of reel shots that show no brand item.**  A little comes off
   the tail of several such shots (spread out in proportion to how much each can
   spare), every shot keeps at least ``keep`` seconds, and shots holding any
   reel evidence of an approved item (confirmed or possible) are never touched.
2. **Then shorten the added clips**, evenly from both ends, but never below
   ``config.RECOVERY_MIN_SECONDS``, so the action stays recognisable.
3. If it still cannot fit, the added clips stay whole (shortening them would gain
   nothing): the creator is told and decides.

Nothing here knows about any campaign: it works from the reel's shot cuts, the
check's own evidence and the duration rule in the brand guide.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import config
from repair.assembler import Insertion
from schemas import EvidenceRole

FRAME = 1 / 30


@dataclass
class Fit:
    insertions: list[Insertion]
    drops: list[tuple[float, float]] = field(default_factory=list)   # reel spans left out (original reel time)
    reel_seconds: float = 0.0       # taken from the reel's own shots
    clip_seconds: float = 0.0       # taken from the added clips
    shots: int = 0                  # how many reel shots were shaved
    total: float = 0.0
    fits: bool = True


def protected_spans(results, requirements) -> list[tuple[float, float]]:
    """Reel moments that show, or may show, an approved brand item: never shortened.

    Every piece of reel evidence counts: the confirmed moment of a passed item, and the
    possible moments of an item the check could not confirm (the creator may still be
    relying on that footage)."""
    approved = {q.id for q in requirements if q.approved}
    spans = []
    for r in results:
        if r.requirement_id not in approved:
            continue
        for e in r.evidence:
            if e.role != EvidenceRole.REEL:
                continue
            if e.interval_start is not None and e.interval_end is not None:
                spans.append((float(e.interval_start), float(e.interval_end) + 0.2))
            elif e.timestamp is not None:
                spans.append((float(e.timestamp) - 0.1, float(e.timestamp) + 0.1))
    return spans


def fit_to_length(reel_seconds: float, insertions: list[Insertion], cuts: list[float] | None, max_seconds: float | None,
                  protected: list[tuple[float, float]] | None = None, keep: float = 0.5,
                  clip_min: float = config.RECOVERY_MIN_SECONDS, margin: float = 0.05) -> Fit:
    total = reel_seconds + sum(i.length for i in insertions)
    if not max_seconds or total <= max_seconds or not insertions:
        return Fit(list(insertions), total=total, fits=not max_seconds or total <= max_seconds)
    excess = total - max_seconds + margin
    protected = protected or []
    points = [i.at for i in insertions]

    # 1. the tails of reel shots that show no brand item
    bounds = sorted({0.0, *[c for c in (cuts or []) if 0 < c < reel_seconds], reel_seconds})
    spare = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        room = (b - a) - keep
        if room < FRAME or any(s < b and e > a for s, e in protected):
            continue
        if any(a + keep < p < b - 1e-6 for p in points):      # a clip goes inside this shot: leave it whole
            continue
        spare.append((a, b, room))
    drops, taken = [], 0.0
    available = sum(r for _, _, r in spare)
    if available > 0:
        share = min(1.0, excess / available)
        for a, b, room in spare:
            # whole frames, rounded up so the total really makes room (never more than the shot can spare)
            cut = min(math.floor(room / FRAME + 1e-6), math.ceil(room * share / FRAME - 1e-6)) * FRAME
            if cut >= FRAME:
                drops.append((round(b - cut, 3), round(b, 3)))
                taken += cut
    remaining = max(0.0, excess - taken)
    if remaining < 1.5 * FRAME and reel_seconds - taken + sum(i.length for i in insertions) <= max_seconds:
        remaining = 0.0                    # frame rounding left a sliver: the safety margin already covers it

    # 2. the added clips, evenly from both ends, never below the recognisable minimum
    fitted, clip_taken = list(insertions), 0.0
    if remaining > 1e-6:
        rooms = [max(0.0, i.length - clip_min) for i in insertions]
        if sum(rooms) > 0:
            share = min(1.0, remaining / sum(rooms))
            fitted = []
            for ins, room in zip(insertions, rooms):
                cut = room * share
                fitted.append(replace(ins, start=ins.start + cut / 2, end=ins.end - cut / 2))
                clip_taken += cut
        remaining = max(0.0, remaining - clip_taken)
    new_total = reel_seconds - taken + sum(i.length for i in fitted)
    if new_total > max_seconds + 1e-6 and clip_taken:
        # It cannot fit anyway: keep the added clips whole and let the creator decide.
        fitted, clip_taken = list(insertions), 0.0
        new_total = reel_seconds - taken + sum(i.length for i in fitted)
    return Fit(fitted, drops, round(taken, 3), round(clip_taken, 3), len(drops), round(new_total, 3), new_total <= max_seconds + 1e-6)
