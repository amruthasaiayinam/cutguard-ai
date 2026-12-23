"""Requirement-specific footage retrieval with competing descriptions.

Why raw CLIP similarity is not enough
-------------------------------------
A short, generic description ("fresh strawberry preparation") scores fairly
high on *every* frame with strawberries, including a finished waffle.  Raw
cosine values are also not comparable between prompts: some descriptions
simply score higher on everything.

What this module does instead (all generic, nothing campaign-specific)
---------------------------------------------------------------------
1. **Prompt ensembles.**  Each requirement is embedded through several phrasings
   ("a photo of …", "a close-up photo of …", …) and averaged, which is the
   standard way to make CLIP zero-shot matching less sensitive to wording.
2. **Per-requirement standardisation.**  For every requirement we compute how
   *unusually* well each frame matches it compared with all the footage in the
   job (reel + raw clips): a z-score.  This removes the "generic prompt scores
   high everywhere" bias.
3. **Competing descriptions decide ownership.**  A frame supports a requirement
   only if that requirement has the highest z-score on the frame among all the
   campaign's visual requirements (or is within a small tie margin of it, when
   the frame genuinely shows both).  So one segment can no longer be suggested
   for several unrelated requirements; it can serve two only when it matches both
   about equally well.
4. **Temporal evidence.**  Supporting frames must form a run of consecutive
   samples; isolated frames are ignored.
5. **Absolute floor.**  A minimum raw similarity keeps footage that matches
   nothing from being suggested just because it is the "least bad" frame.

CLIP only *retrieves candidates* here.  A candidate becomes "validated" only by
the optional consent-gated vision check (see ``validate_candidates``) or by the
creator's own confirmation in the interface.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import re

import numpy as np

import config
from schemas import EvidenceRole, Finding, FrameEvidence, Requirement, RequirementType, Status, VerificationResult

SEMANTIC = (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING)
VISUAL_TEMPLATES = ("{}", "a photo of {}", "a close-up photo of {}", "a video frame showing {}")
TEXT_TEMPLATES = ('a sign that says "{}"', 'decorative lettering that reads "{}"', 'the words "{}" written on a surface')


@dataclass
class RetrievalRules:
    floor: float = config.RETRIEVAL_FLOOR              # minimum ensemble CLIP similarity
    tie: float = config.RETRIEVAL_TIE                  # a rival this close still lets a frame be shared
    duplicate: float = config.RETRIEVAL_DUPLICATE      # requirement texts this similar are the same item
    sibling: float = config.RETRIEVAL_SIBLING          # sub-items of one parent ("prep - cutting" / "prep - cooking")
    low: float = config.RETRIEVAL_LOW_FLOOR            # recovery only: a moment may extend over owned frames down to this
                                                       # as long as one of its frames reaches ``anchor`` (hysteresis)
    anchor: float = config.RETRIEVAL_ANCHOR
    shot_join: float = config.RETRIEVAL_SHOT_JOIN       # back-to-back shots join if their mean match differs by at most this
    standout_z: float = config.RETRIEVAL_STANDOUT_Z     # co-occurring items: unusual for this item (z vs all job footage) ...
    standout_gap: float = config.RETRIEVAL_STANDOUT_GAP # ... and clearly more unusual than every competing item
    min_frames: int = 2                                # consecutive samples (5 fps) for a candidate
    gap: float = config.SEGMENT_GAP_SECONDS


@dataclass
class Pool:
    """All sampled frames of one job (reel + raw clips) with their embeddings.

    ``cuts``: per video, the first sampled timestamp of each new shot.  A
    matching moment never runs across a cut, so evidence and inserted footage
    stay inside one shot.
    """
    frames: list[dict]
    embeddings: np.ndarray
    cuts: dict = field(default_factory=dict)


def requirement_text(q: Requirement) -> str:
    return (q.target or q.description or "").strip()


def requirement_texts(q: Requirement) -> list[str]:
    """The guide's own wording and the parsed visual phrase, both.

    The parsed phrase is concrete ("coffee machine dispensing coffee") but can
    drop the word that tells two items apart ("Strawberry preparation - cooking"
    became "Strawberries being prepared").  Searching with both keeps the
    distinguishing words from either.
    """
    from document_engine.targets import visual_phrase
    texts = []
    for text in (q.target, q.description):
        text = visual_phrase(re.sub(r"\s+[-–—:]\s+", ", ", (text or "").strip()))
        if text and text.lower() not in [t.lower() for t in texts]:
            texts.append(text)
    return texts


def concept_vectors(model, requirements: list[Requirement]) -> dict[str, np.ndarray]:
    """Ensemble text embedding per retrievable requirement (visual and on-screen text)."""
    vectors = {}
    for q in requirements:
        if not q.approved:
            continue
        if q.type in SEMANTIC:
            prompts = [t.format(text) for text in requirement_texts(q) for t in VISUAL_TEMPLATES]
        elif q.type == RequirementType.TEXT and q.target:
            prompts = [t.format(q.target) for t in TEXT_TEMPLATES]
        else:
            continue
        v = model.texts(prompts).mean(axis=0)
        vectors[q.id] = v / np.linalg.norm(v)
    return vectors


@dataclass
class Scores:
    ids: list[str]
    raw: np.ndarray        # frames x requirements, ensemble cosine similarity
    same: np.ndarray       # requirements x requirements: True only for near-identical texts
    text: np.ndarray | None = None   # requirements x requirements text similarity
    nested: np.ndarray | None = None # requirements x requirements: one item's content is contained in the other's
    z: np.ndarray | None = None      # frames x requirements: how unusual each frame is for each item, vs all footage in the job


def nested_items(requirements: list[Requirement], ids: list[str], threshold: float = 0.8) -> np.ndarray:
    """True where one item's content words are (almost) all part of the other's:
    "strawberries cut or prepared" sits inside "strawberry cutting/preparation and
    cooking/sauce-making", so the same footage can genuinely satisfy both."""
    from document_engine.targets import _words
    by_id = {r.id: r for r in requirements}
    words = [_words(by_id[i].description) if i in by_id else set() for i in ids]
    out = np.zeros((len(ids), len(ids)), dtype=bool)
    for a in range(len(ids)):
        for b in range(len(ids)):
            if a != b and words[a] and words[b]:
                out[a, b] = len(words[a] & words[b]) / min(len(words[a]), len(words[b])) >= threshold
    return out


def score(pool_embeddings: np.ndarray, vectors: dict[str, np.ndarray], rules: "RetrievalRules",
          requirements: list[Requirement] | None = None) -> Scores:
    ids = list(vectors)
    matrix = np.stack([vectors[i] for i in ids], axis=1) if ids else np.zeros((pool_embeddings.shape[1], 0))
    text_sim = matrix.T @ matrix if ids else np.zeros((0, 0))
    nested = nested_items(requirements, ids) if requirements else None
    raw = pool_embeddings @ matrix
    z = (raw - raw.mean(axis=0)) / np.maximum(raw.std(axis=0), 1e-6) if len(raw) > 1 else np.zeros_like(raw)
    return Scores(ids, raw, text_sim >= rules.duplicate, text_sim, nested, z)


def support_mask(scores: Scores, rid: str, rules: "RetrievalRules", share_siblings: bool = False, floor: float | None = None) -> np.ndarray:
    """Frames this requirement owns: above the floor and best among competing requirements.

    Every other approved requirement competes; only near-identical texts are
    exempt.  A rival within ``tie`` lets the frame be shared (it genuinely
    matches both); a rival clearly ahead takes the frame.
    """
    k = scores.ids.index(rid)
    raw = scores.raw
    rivals = rival_items(scores, k, rules, share_siblings)
    best_rival = raw[:, rivals].max(axis=1) if rivals else np.full(len(raw), -np.inf)
    owned = raw[:, k] >= best_rival - rules.tie
    owned = owned | standout(scores, k, rivals, rules)
    return (raw[:, k] >= (rules.floor if floor is None else floor)) & owned


def rival_items(scores: Scores, k: int, rules: "RetrievalRules", share_siblings: bool = False) -> list[int]:
    """Every other approved item competes for frames; near-identical texts never do, and in
    recovery neither do sub-items of one parent or nested items (they may share footage)."""
    return [j for j in range(len(scores.ids)) if j != k and not scores.same[k, j]
            and not (share_siblings and scores.text is not None and scores.text[k, j] >= rules.sibling)
            and not (share_siblings and scores.nested is not None and scores.nested[k, j])]


def standout(scores: Scores, k: int, rivals: list[int], rules: "RetrievalRules") -> np.ndarray:
    """Frames where item ``k`` co-occurs with a competing item that merely scores higher.

    A required action is often filmed inside a required place ("a drink being poured"
    in front of "the shop interior").  The place
    then wins every frame on raw similarity, because it is in almost every shot.
    Compared with all the footage in the job, though, those frames are unusual
    for the action and ordinary for the place.  The frame may count for ``k`` too
    when it is unusual for ``k`` (z >= ``standout_z``) and ``k`` is clearly more
    unusual there than every rival (by ``standout_gap``).  Look-alike items that
    are unusual on the same frames (a finished dish vs the same ingredient being cut)
    stay rivals, because neither stands clearly above the other.
    """
    if scores.z is None:
        return np.zeros(len(scores.raw), dtype=bool)
    z = scores.z
    rival_z = z[:, rivals].max(axis=1) if rivals else np.full(len(z), -np.inf)
    return (z[:, k] >= rules.standout_z) & (z[:, k] >= rival_z + rules.standout_gap)


@dataclass
class Run:
    clip: str
    frames: list[dict]
    scores: list[float]
    idx: list[int] = field(default_factory=list)   # pool indices of ``frames``

    @property
    def start(self) -> float: return self.frames[0]["timestamp"]
    @property
    def end(self) -> float: return self.frames[-1]["timestamp"]
    def mass(self, floor: float) -> float: return float(sum(max(0.0, v - floor) for v in self.scores))


CONTIGUOUS_STEP = 0.25   # sampled frames are 0.2 s apart


def runs(frames: list[dict], indices: list[int], mask: np.ndarray, scores: Scores, k: int, gap: float,
         cuts: dict | None = None) -> list[Run]:
    out: list[Run] = []
    cuts = cuts or {}
    for i in sorted(indices, key=lambda i: (frames[i].get("source_video_path") or "", frames[i]["timestamp"])):
        if not mask[i]:
            continue
        clip = frames[i].get("source_video_path") or ""
        t = frames[i]["timestamp"]
        # Back-to-back matching frames stay one moment even across a cut (a fast
        # montage of cooking shots is still cooking).  Skipping over frames that
        # do NOT match is allowed only inside one shot, so a moment never jumps
        # from one subject to another.
        contiguous = bool(out) and t - out[-1].end <= CONTIGUOUS_STEP
        same_shot = not out or not any(out[-1].end < c <= t for c in cuts.get(clip, ()))
        if out and out[-1].clip == clip and (contiguous or (t - out[-1].end <= gap and same_shot)):
            out[-1].frames.append(frames[i]); out[-1].scores.append(float(scores.raw[i, k])); out[-1].idx.append(i)
        else:
            out.append(Run(clip, [frames[i]], [float(scores.raw[i, k])], [i]))
    return out


def _has_core(run: Run, rules: "RetrievalRules", stands_out: np.ndarray | None = None) -> bool:
    """At least ``min_frames`` consecutive frames at or above the floor (weaker frames around it are context),
    or, with ``stands_out``, consecutive frames that stand out for this item (see ``standout``)."""
    streak = 0
    for v, i in zip(run.scores, run.idx):
        strong = v >= rules.floor or (stands_out is not None and bool(stands_out[i]))
        streak = streak + 1 if strong else 0
        if streak >= rules.min_frames:
            return True
    return False


def _shot_pieces(run: Run, cuts: dict) -> list[Run]:
    bounds = [c for c in cuts.get(run.clip, ()) if run.start < c <= run.end]
    pieces, piece = [], Run(run.clip, [], [], [])
    for f, v, i in zip(run.frames, run.scores, run.idx):
        if piece.frames and any(piece.end < c <= f["timestamp"] for c in bounds):
            pieces.append(piece); piece = Run(run.clip, [], [], [])
        piece.frames.append(f); piece.scores.append(v); piece.idx.append(i)
    pieces.append(piece)
    return pieces


def _join_even_shots(found: list[Run], cuts: dict, delta: float) -> list[Run]:
    """Back-to-back shots stay one moment only if they match about equally well.

    A fast montage of cooking shots (means 0.27, 0.28, 0.30) stays together; a
    clearly stronger shot next to a weak look-alike (coffee machine 0.33 beside
    an iced-tea pour 0.27) stands on its own."""
    out: list[Run] = []
    for run in found:
        joined: list[Run] = []
        for piece in _shot_pieces(run, cuts):
            if joined and abs(float(np.mean(piece.scores)) - float(np.mean(joined[-1].scores))) <= delta:
                joined[-1].frames += piece.frames; joined[-1].scores += piece.scores; joined[-1].idx += piece.idx
            else:
                joined.append(piece)
        out.extend(joined)
    return out


def _split_between_siblings(found: list[Run], k: int, scores: Scores, rules: "RetrievalRules", cuts: dict) -> list[Run]:
    """For an item with near-identical siblings ("prep - cutting" / "prep - cooking"),
    a continuous moment is offered shot by shot, so ``assign`` can give the
    cutting shot to one sibling and the cooking shot to the other."""
    if scores.text is None or not any(rules.sibling <= scores.text[k, j] < rules.duplicate
                                      and not (scores.nested is not None and scores.nested[k, j])
                                      for j in range(len(scores.ids)) if j != k):
        return found   # no sibling to divide shots with (nested items share instead)
    return [piece for run in found for piece in _shot_pieces(run, cuts)]


def candidate_runs(q: Requirement, pool: Pool, scores: Scores, indices: list[int], rules: "RetrievalRules",
                   share_siblings: bool = False) -> list[Run]:
    """Moments this requirement owns.  ``share_siblings`` (recovery only): sub-items of
    one parent may both claim a shot; ``assign`` then gives each shot to the sub-item
    it matches better.  Reel verdicts never share, so a sibling cannot cause a pass."""
    if q.id not in scores.ids:
        return []
    k = scores.ids.index(q.id)
    # Recovery (share_siblings) uses hysteresis: owned frames down to ``low`` may
    # form a moment; a moment that dips below ``floor`` needs a stronger peak (``anchor``).
    low = rules.low if share_siblings else rules.floor
    mask = support_mask(scores, q.id, rules, share_siblings, floor=low)
    found = runs(pool.frames, indices, mask, scores, k, rules.gap, pool.cuts)
    found = _join_even_shots(found, pool.cuts, rules.shot_join)
    if share_siblings:
        found = _split_between_siblings(found, k, scores, rules, pool.cuts)
    stands_out = standout(scores, k, rival_items(scores, k, rules, share_siblings), rules) if share_siblings else None
    found = [r for r in found if len(r.frames) >= rules.min_frames and (_has_core(r, rules, stands_out) or max(r.scores) >= rules.anchor)]
    return sorted(found, key=lambda r: r.mass(rules.floor), reverse=True)


def _overlap(a: Run, b: Run) -> float:
    if a.clip != b.clip:
        return 0.0
    inter = min(a.end, b.end) - max(a.start, b.start) + 0.2
    return max(0.0, inter) / (min(a.end - a.start, b.end - b.start) + 0.2)


def _nested(scores: Scores, a: str, b: str) -> bool:
    return scores.nested is not None and bool(scores.nested[scores.ids.index(a), scores.ids.index(b)])


def _co_occurs(scores: Scores, run: Run, a: str, b: str, rules: "RetrievalRules") -> bool:
    """Most of ``a``'s moment stands out for ``a`` against ``b`` (see ``standout``): the footage
    genuinely shows both, e.g. an action filmed inside a required place."""
    if scores.z is None or not run.idx:
        return False
    k, j = scores.ids.index(a), scores.ids.index(b)
    z = scores.z[run.idx]
    return float(np.mean((z[:, k] >= rules.standout_z) & (z[:, k] >= z[:, j] + rules.standout_gap))) >= 0.5


def assign(requirements: list[Requirement], pool: Pool, scores: Scores, indices: list[int], rules: "RetrievalRules") -> dict[str, list[Run]]:
    """Candidates per requirement, resolving one segment claimed by unrelated requirements.

    When two requirements' best segments are the same footage, the segment stays
    with the requirement it matches more strongly (higher mean margin over the
    floor); the other falls back to its next candidate, or to none.  A segment
    is shared only when both requirements match it almost equally well (within
    the tie margin on average), i.e. it genuinely shows both.
    """
    pending = {q.id: candidate_runs(q, pool, scores, indices, rules, share_siblings=True) for q in requirements}
    changed = True
    while changed:
        changed = False
        for a in pending:
            for b in pending:
                if a >= b or not pending[a] or not pending[b]:
                    continue
                ra, rb = pending[a][0], pending[b][0]
                if _overlap(ra, rb) < 0.5 or _nested(scores, a, b):
                    continue   # different footage, or nested items that may share it
                if _co_occurs(scores, ra, a, b, rules) or _co_occurs(scores, rb, b, a, rules):
                    continue   # the footage shows both (an action inside a required place)
                ma, mb = np.mean(ra.scores), np.mean(rb.scores)
                if abs(ma - mb) <= rules.tie:
                    continue
                loser = b if ma > mb else a
                pending[loser] = pending[loser][1:]
                changed = True
    return pending


def snap_to_shot(start: float, end: float, run_start: float, run_end: float, cuts: list[float], step: float = 0.2) -> tuple[float, float]:
    """Keep the padding around matched frames inside the same shot.

    ``cuts`` are the first sampled timestamps of each new shot in the source
    clip.  Padding never crosses into the neighbouring shot, so a "cutting"
    segment does not end with a flash of the next "cooking" shot.
    """
    for c in cuts:
        if start < c <= run_start:
            start = c - min(0.05, step / 4)
        if run_end < c <= end + step:
            end = min(end, max(run_end, c - 0.75 * step))
    return start, end


def whole_shots(run: Run, pool: Pool, indices: list[int], scores: Scores, k: int, rules: "RetrievalRules",
                clip_end: float) -> tuple[float, float]:
    """The footage to offer for a matched moment, cut the way an editor would.

    * Whole shots: from the cut before the moment to the cut after it.
    * At least ``config.RECOVERY_MIN_SECONDS`` so a viewer can recognise the
      action: a too-short shot grows into a neighbouring shot, but only one that
      still matches this item (mean score >= ``rules.low``).
    * At most ``config.RECOVERY_MAX_SECONDS``, centred on the best-matching frame.
    """
    bounds = sorted({0.0, *[c for c in pool.cuts.get(run.clip, ()) if 0 < c < clip_end], clip_end})
    shots = list(zip(bounds[:-1], bounds[1:]))
    # the shots that hold this moment's frames (cuts may fall between samples, so test each frame)
    inside = sorted({n for f in run.frames for n, (a, b) in enumerate(shots) if a - 1e-6 <= f["timestamp"] < b - 1e-6})
    first, last = (min(inside), max(inside)) if inside else (0, len(shots) - 1)
    frame_scores = {round(pool.frames[i]["timestamp"], 2): float(scores.raw[i, k]) for i in indices
                    if (pool.frames[i].get("source_video_path") or "") == run.clip}
    def shot_mean(n: int) -> float:
        a, b = shots[n]
        vals = [v for t, v in frame_scores.items() if a <= t < b]
        return float(np.mean(vals)) if vals else -1.0
    while shots[last][1] - shots[first][0] < config.RECOVERY_MIN_SECONDS:
        options = [n for n in (first - 1, last + 1) if 0 <= n < len(shots) and shot_mean(n) >= rules.low]
        if not options:
            break
        n = max(options, key=shot_mean)
        first, last = min(first, n), max(last, n)
    start, end = shots[first][0], shots[last][1]
    if end - start > config.RECOVERY_MAX_SECONDS:
        peak = run.frames[int(np.argmax(run.scores))]["timestamp"]
        start = max(start, min(peak - config.RECOVERY_MAX_SECONDS / 2, end - config.RECOVERY_MAX_SECONDS))
        end = start + config.RECOVERY_MAX_SECONDS
    return start, end


def to_evidence(found: list[Run], pool: Pool, indices: list[int], rules: "RetrievalRules", limit: int = 3, pad: float = 0.3,
                cuts: dict[str, list[float]] | None = None, scores: Scores | None = None, rid: str | None = None) -> list[FrameEvidence]:
    # Up to ``limit`` distinct segments, strongest first, so the right moment is
    # offered even when a lookalike elsewhere in the same clip ranks higher.
    # Two moments inside one shot both grow to that whole shot: offer it once.
    best = found
    cuts = cuts if cuts is not None else pool.cuts
    clip_end: dict[str, float] = {}
    for i in indices:
        f = pool.frames[i]
        c = f.get("source_video_path") or ""
        clip_end[c] = max(clip_end.get(c, 0.0), f["timestamp"] + 0.2)
    out = []
    for r in best:
        if len(out) >= limit:
            break
        rank = len(out) + 1
        peak = r.frames[int(np.argmax(r.scores))]
        if scores is not None and rid in scores.ids:
            start, end = whole_shots(r, pool, indices, scores, scores.ids.index(rid), rules, clip_end.get(r.clip, r.end + pad))
        else:
            start, end = max(0.0, r.start - pad), min(clip_end.get(r.clip, r.end + pad), r.end + pad)
            if cuts and cuts.get(r.clip):
                start, end = snap_to_shot(start, end, r.start, r.end, cuts[r.clip])
        start, end = max(0.0, start), end
        if any(e.source_video_path == r.clip and min(end, e.interval_end) - max(start, e.interval_start) >= 0.8 * min(end - start, e.interval_end - e.interval_start)
               for e in out):
            continue   # the same footage as a suggestion already offered
        out.append(FrameEvidence(
            timestamp=peak["timestamp"], path=peak.get("path"), source_video_path=r.clip, role=EvidenceRole.RECOVERY_CANDIDATE,
            score=round(float(max(r.scores)), 4), interval_start=round(max(0.0, start), 2), interval_end=round(end, 2),
            note=f"Candidate {rank}: {Path(r.clip).name}, {len(r.frames)} matching frames",
        ))
    return out


def reel_run(q: Requirement, pool: Pool, scores: Scores, reel_indices: list[int], rules: "RetrievalRules") -> Run | None:
    found = candidate_runs(q, pool, scores, reel_indices, rules)
    if q.type == RequirementType.OPENING:
        window = float(q.parameters.get("window_seconds", 3))
        found = [r for r in found if r.start <= window]
    return found[0] if found else None


def reel_result(q: Requirement, pool: Pool, scores: Scores, reel_indices: list[int], rules: "RetrievalRules",
                requirements: list[Requirement]) -> VerificationResult:
    """Is this requirement shown in the finished reel?  PASS needs owned, consecutive evidence."""
    method = "CLIP prompt ensemble on the finished reel + competing requirements + temporal consistency"
    base = dict(requirement_id=q.id, expected=q.description, method=method)
    needed = config.ACTIVITY_MIN_SUPPORT_FRAMES if q.type == RequirementType.ACTIVITY else config.VISUAL_MIN_SUPPORT_FRAMES
    window = float(q.parameters.get("window_seconds", 3)) if q.type == RequirementType.OPENING else None
    where = f" within the first {window:g}s" if window is not None else ""
    indices = [i for i in reel_indices if window is None or pool.frames[i]["timestamp"] <= window]
    if not indices or q.id not in scores.ids:
        return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.NOT_CHECKED, actual="Nothing to check",
                                  reason="No reel frames were available for this check.", recommendation="Re-upload the finished reel and run again.")
    k = scores.ids.index(q.id)
    found = candidate_runs(q, pool, scores, indices, RetrievalRules(**{**rules.__dict__, "min_frames": 1}))
    good = [r for r in found if len(r.frames) >= needed]
    def frame_ev(r, note):
        order = sorted(range(len(r.frames)), key=lambda i: -r.scores[i])[:3]
        return [FrameEvidence(timestamp=r.frames[i]["timestamp"], path=r.frames[i].get("path"), score=round(r.scores[i], 4), note=note,
                              role=EvidenceRole.REEL, interval_start=r.start, interval_end=r.end) for i in order]
    if good:
        # Where: the moment with the single best match (look-alikes such as a
        # green dessert vs. a green drink can collect more weak frames).  If
        # another separate moment is almost as good, say both, not one.
        ranked = sorted(good, key=lambda r: (-max(r.scores), -r.mass(rules.floor)))
        run = ranked[0]
        close = [r for r in ranked[1:] if max(run.scores) - max(r.scores) <= config.RETRIEVAL_CLOSE_CALL]
        evidence = frame_ev(run, "Reel frame showing this")
        also = ""
        if close:
            evidence += frame_ev(close[0], "Another moment that may show this")[:1]
            also = f" (also possibly at {close[0].start:.1f}s)"
        return VerificationResult(**base, status=Status.PASS, finding=Finding.SATISFIED, score=round(max(run.scores), 4),
                                  evidence=evidence,
                                  actual=f"Shown in the reel at {run.start:.1f}–{run.end:.1f}s{where}{also}",
                                  reason=(f"{len(run.frames)} consecutive sampled frames matched this better than every other approved requirement. "
                                          "Similarity is a ranking score, not a probability."),
                                  recommendation="No action needed. Spot-check the evidence before posting.")
    best_i = max(indices, key=lambda i: scores.raw[i, k])
    best = float(scores.raw[best_i, k])
    frame = pool.frames[best_i]
    ev = [FrameEvidence(timestamp=frame["timestamp"], path=frame.get("path"), score=round(best, 4), role=EvidenceRole.REEL,
                        note="Closest reel frame (not enough on its own)")]
    if best >= rules.floor:
        if found:
            why = f"only {max(len(r.frames) for r in found)} matching frame(s) were found where {needed} in a row are needed"
        else:
            rival_k = int(np.argmax([scores.raw[best_i, j] if j != k else -1 for j in range(len(scores.ids))]))
            rival = next((r for r in requirements if r.id == scores.ids[rival_k]), None)
            why = f"the closest frame ({frame['timestamp']:.1f}s) matches “{(rival.target or rival.description) if rival else 'another requirement'}” better"
        return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.AMBIGUOUS, score=round(best, 4), evidence=ev,
                                  actual=f"Possible match{where}, not confirmed", reason=f"Evidence is ambiguous: {why}.",
                                  recommendation="Watch that moment and confirm, or add clearer footage.")
    return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.NOT_DETECTED, score=round(best, 4), evidence=ev,
                              actual=f"Not detected in sampled reel frames{where}",
                              reason="No sampled frame matched this requirement well enough. This is not proof it is missing.",
                              recommendation="Check the reel yourself. If it is missing, add it from your raw clips.")


def closer_look(q: Requirement, result: VerificationResult, pool: Pool, scores: Scores, reel_idx: list[int],
                rules: "RetrievalRules", model, vectors: dict[str, np.ndarray], frames_at) -> VerificationResult:
    """Decide a close call on every frame of the moment instead of 5 samples a second.

    When a reel verdict sits within ``config.RETRIEVAL_CLOSE_BAND`` of the floor, or is a
    "possible match", which frames happened to be sampled can decide it.  Here the moments
    where the item possibly appears are decoded at full frame rate (``frames_at(clip, start,
    end)``) and judged by the same rule: the same floor, the same competing items (and the
    co-occurrence rule, with z-scores against the same job footage), and the same minimum
    duration (``needed`` sampled frames 0.2 s apart are guaranteed only for content lasting
    ``needed`` x 0.2 s, so that much in a row is required: 0.4 s for an object, 0.6 s for an action).
    It works both ways: a borderline pass that does not hold up becomes a possible match.
    """
    if q.type not in SEMANTIC or q.id not in scores.ids or result.score is None:
        return result
    close_pass = result.status == Status.PASS and result.score < rules.floor + config.RETRIEVAL_CLOSE_BAND
    possible = result.status != Status.PASS and result.finding == Finding.AMBIGUOUS
    if not (close_pass or possible):
        return result
    k = scores.ids.index(q.id)
    needed = config.ACTIVITY_MIN_SUPPORT_FRAMES if q.type == RequirementType.ACTIVITY else config.VISUAL_MIN_SUPPORT_FRAMES
    # ``needed`` samples 0.2 s apart are guaranteed (whatever the sampling phase) only for content that
    # lasts needed x 0.2 s, so that is the frame-exact equivalent of the sampled rule.
    span_needed = needed * config.SAMPLE_STEP_SECONDS
    window = float(q.parameters.get("window_seconds", 3)) if q.type == RequirementType.OPENING else None
    # where to look: stretches of reel samples at or above the lower floor (ownership-free), best first
    groups: list[list[int]] = []
    for i in sorted(reel_idx, key=lambda i: pool.frames[i]["timestamp"]):
        if scores.raw[i, k] < rules.low:
            continue
        if groups and pool.frames[i]["timestamp"] - pool.frames[groups[-1][-1]]["timestamp"] <= 0.25:
            groups[-1].append(i)
        else:
            groups.append([i])
    groups = sorted(groups, key=lambda g: -max(scores.raw[i, k] for i in g))[:3]
    if not groups:
        return result
    matrix = np.stack([vectors[i] for i in scores.ids], axis=1)
    mu, sd = scores.raw.mean(axis=0), np.maximum(scores.raw.std(axis=0), 1e-6)
    best = None   # (seconds in a row, start, end, peak frame, peak score)
    for g in groups:
        clip = pool.frames[g[0]].get("source_video_path") or ""
        a, b = pool.frames[g[0]]["timestamp"] - config.SAMPLE_STEP_SECONDS, pool.frames[g[-1]]["timestamp"] + config.SAMPLE_STEP_SECONDS
        dense = frames_at(clip, max(0.0, a), b)
        if len(dense) < 2:
            continue
        raw = model.embeddings(dense) @ matrix
        local = Scores(scores.ids, raw, scores.same, scores.text, scores.nested, (raw - mu) / sd)
        ok = support_mask(local, q.id, rules)
        step = np.median(np.diff([f["timestamp"] for f in dense])) if len(dense) > 1 else 1 / 30
        run_start = None
        for n, f in enumerate(dense + [None]):
            if f is not None and ok[n] and (window is None or f["timestamp"] <= window):
                run_start = n if run_start is None else run_start
                continue
            if run_start is not None:
                s0, s1 = dense[run_start]["timestamp"], dense[n - 1]["timestamp"]
                seconds = s1 - s0 + step
                peak = run_start + int(np.argmax(raw[run_start:n, k]))
                if best is None or seconds > best[0]:
                    best = (seconds, s0, s1 + step, dense[peak], float(raw[peak, k]))
                run_start = None
    if best is None:
        best = (0.0, None, None, None, None)
    seconds, s0, s1, peak, peak_score = best
    where = f" within the first {window:g}s" if window is not None else ""
    note = (f"Close call, so every frame of that moment was checked: {seconds:.2f} s in a row matched this better than "
            f"every other approved requirement (at least {span_needed:.1f} s needed).")
    if seconds + 1e-6 >= span_needed and seconds > 0:
        evidence = [e for e in result.evidence if e.role != EvidenceRole.REEL] + [FrameEvidence(
            timestamp=peak["timestamp"], path=peak.get("path"), score=round(peak_score, 4), role=EvidenceRole.REEL,
            interval_start=round(s0, 2), interval_end=round(s1, 2), note="Reel frame showing this (every frame checked)")]
        return result.model_copy(update=dict(status=Status.PASS, finding=Finding.SATISFIED, score=round(peak_score, 4), evidence=evidence,
                                             actual=f"Shown in the reel at {s0:.1f}–{s1:.1f}s{where}", reason=note,
                                             recommendation="No action needed. Spot-check the evidence before posting."))
    if close_pass:
        return result.model_copy(update=dict(status=Status.NEEDS_REVIEW, finding=Finding.AMBIGUOUS, actual=f"Possible match{where}, not confirmed",
                                             reason=note.replace("matched", "matched only"),
                                             recommendation="Watch that moment and confirm, or add clearer footage."))
    return result


def reel_moments(q: Requirement, pool: Pool, scores: Scores, reel_indices: list[int], rules: "RetrievalRules", limit: int = 2) -> list[Run]:
    """Best separate reel moments for a closer look (siblings may share; best match first)."""
    found = candidate_runs(q, pool, scores, reel_indices, rules, share_siblings=True)
    if q.type == RequirementType.OPENING:
        window = float(q.parameters.get("window_seconds", 3))
        found = [r for r in found if r.start <= window]
    return sorted(found, key=lambda r: -max(r.scores))[:limit]


def vision_text(q: Requirement, rivals: list[str] | None = None) -> str:
    """What the vision model is asked about: the guide's wording, the parsed visual
    phrase, and any near-identical sibling items it must not be confused with."""
    text = f"{q.description} ({q.target})" if q.target and q.target.strip().lower() != q.description.strip().lower() else (q.target or q.description)
    if rivals:
        text += ". This is a different checklist item from: " + "; ".join(rivals) + ". Answer no if the clip only shows that instead"
    return text


def sibling_rivals(q: Requirement, requirements: list[Requirement], scores: Scores, rules: "RetrievalRules") -> list[str]:
    """Other approved items worded almost the same (e.g. "prep - cutting" vs "prep - cooking")."""
    if scores.text is None or q.id not in scores.ids:
        return []
    k = scores.ids.index(q.id)
    by_id = {r.id: r for r in requirements}
    return [by_id[i].description for j, i in enumerate(scores.ids)
            if j != k and i in by_id and rules.sibling <= scores.text[k, j] < rules.duplicate]


def lookalike_rivals(q: Requirement, requirements: list[Requirement], scores: Scores, indices: list[int],
                     rules: "RetrievalRules", margin: float = 0.01) -> list[str]:
    """Other approved items that CLIP can hardly tell apart from ``q`` on this footage: on the
    frames where ``q`` scores at least the lower floor, they score within ``margin`` of it on
    average (two similar products that differ in one detail).  Named in the
    vision question so the model can say "that is the other item"."""
    if q.id not in scores.ids:
        return []
    k = scores.ids.index(q.id)
    frames = [i for i in indices if scores.raw[i, k] >= rules.low]
    if not frames:
        return []
    by_id = {r.id: r for r in requirements}
    out = []
    for j, rid in enumerate(scores.ids):
        if j == k or rid not in by_id or not by_id[rid].approved or by_id[rid].type not in SEMANTIC or scores.same[k, j]:
            continue
        if float(np.mean(np.abs(scores.raw[frames, j] - scores.raw[frames, k]))) <= margin:
            out.append(by_id[rid].description)
    return out


def frames_in(pool: Pool, indices: list[int], clip: str, start: float, end: float, count: int = 3) -> list[str]:
    """Evenly spaced frame images from a candidate interval (for validation)."""
    inside = [pool.frames[i] for i in indices if (pool.frames[i].get("source_video_path") or "") == clip
              and start <= pool.frames[i]["timestamp"] <= end and pool.frames[i].get("path")]
    if not inside:
        return []
    picks = np.linspace(0, len(inside) - 1, min(count, len(inside))).round().astype(int)
    return [inside[i]["path"] for i in dict.fromkeys(picks.tolist())]


# ---------------------------------------------------------------- evaluation hook
def evaluation_method(model, reqs, reel_frames, reel_emb, frames, emb, rules=None):
    """Same retrieval the product uses, on cached frames (for evaluation/recovery_eval.py)."""
    from evaluation.recovery_eval import short
    from repair.placement import exact_cuts, shot_changes
    rules = rules or RetrievalRules()
    all_frames = [dict(f, source_video_path=f.get("source_video_path") or "reel") for f in reel_frames] + frames
    by_clip: dict[str, list[dict]] = {}
    for f in all_frames:
        by_clip.setdefault(f["source_video_path"], []).append(f)
    def cuts_for(clip, fs):
        path = Path(clip).expanduser()
        return exact_cuts(path, shot_changes(fs)) if path.is_file() else shot_changes(fs)
    pool = Pool(all_frames, np.vstack([reel_emb, emb]), {c: cuts_for(c, fs) for c, fs in by_clip.items()})
    reel_idx = list(range(len(reel_frames)))
    raw_idx = list(range(len(reel_frames), len(reel_frames) + len(frames)))
    scores = score(pool.embeddings, concept_vectors(model, reqs), rules, reqs)
    assigned = assign(reqs, pool, scores, raw_idx, rules)
    out = {}
    vectors = concept_vectors(model, reqs)
    import tempfile
    from video_engine.dense import frames_between
    dense_dir = Path(tempfile.gettempdir()) / "cutguard-dense"
    def frames_at(clip, a, b):
        path = Path(clip).expanduser()
        return frames_between(path, a, b, dense_dir) if path.is_file() else []
    for q in reqs:
        verdict = (closer_look(q, reel_result(q, pool, scores, reel_idx, rules, reqs), pool, scores, reel_idx, rules, model, vectors, frames_at).status.value
                   if q.type in SEMANTIC else "OCR")
        found = to_evidence(assigned.get(q.id, []), pool, raw_idx, rules, scores=scores, rid=q.id)
        top = [(short(e.source_video_path), e.interval_start, e.interval_end) for e in found]
        out[q.id] = (verdict, top[0] if top else None, top)
    return out
