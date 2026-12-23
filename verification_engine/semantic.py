"""Reel-first semantic verification and raw-footage recovery search.

Two different questions are answered here, on purpose, by two functions:

* ``verify_on_reel``   – does the *finished reel* show what the brand asked for?
* ``find_recovery``    – which *raw clips* might contain that content?

Neither answer depends on the other.  A reel can satisfy a requirement with
footage that never appeared in the uploaded raw clips, and raw clips are
optional.  Source-shot preservation (was *this exact* shot kept?) is a third,
separate question handled only by the optional revision-continuity flow.

Evidence rule
-------------
A frame *supports* a requirement when

1. its cosine similarity to the requirement prompt is at least
   ``threshold`` (absolute evidence), and
2. the requirement prompt beats every *contrast prompt* on that frame
   (relative evidence).  Contrast prompts are the other approved visual
   requirements of the same campaign, so "cutting fruit" must out-score
   "cooking fruit" on a frame before that frame counts as cutting.

A requirement PASSES only when supporting frames form a temporally
consistent segment (several neighbouring samples, not one lucky frame).
Absence of support is reported as NOT_DETECTED / NEEDS_REVIEW, never FAIL,
because a model missing something is not proof that it is absent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

import config
from schemas import EvidenceRole, Finding, FrameEvidence, Requirement, RequirementType, Status, VerificationResult

SEMANTIC_TYPES = (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING)


@dataclass
class EvidenceRules:
    threshold: float = config.VISUAL_THRESHOLD
    min_support_frames: int = config.VISUAL_MIN_SUPPORT_FRAMES
    activity_min_support_frames: int = config.ACTIVITY_MIN_SUPPORT_FRAMES
    segment_gap_seconds: float = config.SEGMENT_GAP_SECONDS

    def required_frames(self, requirement: Requirement) -> int:
        # Actions unfold over time; a single still is weak evidence of an action.
        if requirement.type == RequirementType.ACTIVITY:
            return self.activity_min_support_frames
        return self.min_support_frames


@dataclass
class Segment:
    frames: list[dict]
    scores: list[float]

    @property
    def start(self) -> float:
        return self.frames[0]["timestamp"]

    @property
    def end(self) -> float:
        return self.frames[-1]["timestamp"]

    @property
    def peak_index(self) -> int:
        return int(np.argmax(self.scores))

    @property
    def peak_score(self) -> float:
        return float(max(self.scores))

    def evidence_mass(self, threshold: float) -> float:
        """How much support the run gives: sum of each frame's margin above the bar.

        Rewards both strength and duration, so neither a long run of barely
        similar frames nor a single sharp frame dominates on its own.
        """
        return float(sum(max(0.0, score - threshold) for score in self.scores))


@dataclass
class FrameScores:
    """Per-frame scores of one requirement prompt against a frame list."""
    target: np.ndarray                    # cosine(frame, requirement prompt)
    wins_contrast: np.ndarray             # bool: prompt beats every contrast prompt
    best_rival: list[str | None] = field(default_factory=list)


def prompt_for(requirement: Requirement) -> str:
    return (requirement.target or requirement.description).strip()


def contrast_prompts(requirement: Requirement, requirements: list[Requirement]) -> list[str]:
    """Other approved semantic requirements act as rival hypotheses."""
    own = prompt_for(requirement).lower()
    rivals = []
    for other in requirements:
        if other.id == requirement.id or not other.approved or other.type not in SEMANTIC_TYPES:
            continue
        text = prompt_for(other)
        if text.lower() != own and text not in rivals:
            rivals.append(text)
    return rivals


def distinct_rivals(prompt_embedding: np.ndarray, rival_embeddings: np.ndarray | None, rivals: list[str],
                    max_similarity: float | None = None) -> tuple[np.ndarray | None, list[str]]:
    """Drop rivals that describe essentially the same thing as the target.

    Two near-identical requirements would otherwise block each other forever:
    neither prompt could ever out-score the other on any frame.
    """
    if rival_embeddings is None or not rivals:
        return None, []
    max_similarity = config.RIVAL_DUPLICATE_SIMILARITY if max_similarity is None else max_similarity
    keep = [i for i in range(len(rivals)) if float(rival_embeddings[i] @ prompt_embedding) < max_similarity]
    return (rival_embeddings[keep], [rivals[i] for i in keep]) if keep else (None, [])


def score_frames(frame_embeddings: np.ndarray, prompt_embedding: np.ndarray, rival_embeddings: np.ndarray | None, rivals: list[str]) -> FrameScores:
    target = frame_embeddings @ prompt_embedding if len(frame_embeddings) else np.zeros(0)
    if rival_embeddings is None or not len(rivals) or not len(frame_embeddings):
        return FrameScores(target=target, wins_contrast=np.ones(len(target), dtype=bool), best_rival=[None] * len(target))
    rival_scores = frame_embeddings @ rival_embeddings.T          # frames x rivals
    best = rival_scores.max(axis=1)
    names = [rivals[int(i)] for i in rival_scores.argmax(axis=1)]
    return FrameScores(target=target, wins_contrast=target > best, best_rival=names)


def supporting_segments(frames: list[dict], scores: FrameScores, threshold: float, gap: float) -> list[Segment]:
    """Group supporting frames (per source clip) into temporally contiguous runs."""
    order = sorted(range(len(frames)), key=lambda i: (frames[i].get("source_video_path") or "", frames[i]["timestamp"]))
    segments: list[Segment] = []
    current: Segment | None = None
    for i in order:
        if not (scores.target[i] >= threshold and scores.wins_contrast[i]):
            continue
        frame = frames[i]
        same_clip = current is not None and current.frames[-1].get("source_video_path") == frame.get("source_video_path")
        if current is not None and same_clip and frame["timestamp"] - current.end <= gap:
            current.frames.append(frame); current.scores.append(float(scores.target[i]))
        else:
            current = Segment([frame], [float(scores.target[i])]); segments.append(current)
    return sorted(segments, key=lambda s: (len(s.frames), s.peak_score), reverse=True)


def strongest_qualifying(segments: list[Segment], needed: int, threshold: float) -> Segment | None:
    """Among runs long enough to count, the one with the most evidence mass.

    Choosing the *longest* run let a long run of loosely similar frames (a
    green dessert) win over the actual content (matcha); choosing the highest
    single peak let a two-frame glimpse beat a full shot.
    """
    qualifying = [s for s in segments if len(s.frames) >= needed]
    return max(qualifying, key=lambda s: (s.evidence_mass(threshold), s.peak_score)) if qualifying else None


def _evidence(frame: dict, score: float, role: EvidenceRole, note: str, interval: tuple[float, float] | None = None) -> FrameEvidence:
    return FrameEvidence(
        timestamp=frame["timestamp"], path=frame.get("path"), score=round(float(score), 4), note=note, role=role,
        source_video_path=frame.get("source_video_path") if role != EvidenceRole.REEL else None,
        interval_start=interval[0] if interval else None, interval_end=interval[1] if interval else None,
    )


def verify_on_reel(requirement: Requirement, reel_frames: list[dict], reel_embeddings: np.ndarray, prompt_embedding: np.ndarray,
                   rival_embeddings: np.ndarray | None, rivals: list[str], rules: EvidenceRules | None = None,
                   duration: float | None = None) -> VerificationResult:
    rules = rules or EvidenceRules()
    frames, embeddings = reel_frames, reel_embeddings
    window = None
    if requirement.type == RequirementType.OPENING:
        window = float(requirement.parameters.get("window_seconds", 3))
        keep = [i for i, frame in enumerate(reel_frames) if frame["timestamp"] <= window]
        frames = [reel_frames[i] for i in keep]
        embeddings = reel_embeddings[keep] if keep else reel_embeddings[:0]
    method = "CLIP text-to-image on finished reel + rival-prompt contrast + temporal consistency"
    base = dict(requirement_id=requirement.id, expected=requirement.description, method=method)
    if not frames:
        return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.NOT_CHECKED,
                                  actual="No sampled frames in the window to check",
                                  reason="The reel produced no frames for this check.", recommendation="Re-upload the finished video and run again.")
    scores = score_frames(embeddings, prompt_embedding, rival_embeddings, rivals)
    segments = supporting_segments(frames, scores, rules.threshold, rules.segment_gap_seconds)
    needed = rules.required_frames(requirement)
    where = f" within the first {window:g}s" if window is not None else ""
    best_i = int(np.argmax(scores.target))
    best_score = float(scores.target[best_i])
    seg = strongest_qualifying(segments, needed, rules.threshold)
    if seg is not None:
        evidence = [_evidence(frame, score, EvidenceRole.REEL, f"Reel frame supporting '{prompt_for(requirement)}'", (seg.start, seg.end))
                    for frame, score in sorted(zip(seg.frames, seg.scores), key=lambda x: -x[1])[:3]]
        return VerificationResult(**base, status=Status.PASS, finding=Finding.SATISFIED, score=round(seg.peak_score, 4), evidence=evidence,
                                  actual=f"Shown in the reel at {seg.start:.1f}–{seg.end:.1f}s{where}",
                                  reason=(f"{len(seg.frames)} consecutive sampled frames matched the requirement (peak similarity {seg.peak_score:.2f}, "
                                          f"threshold {rules.threshold:.2f}) and out-scored every other approved visual requirement. "
                                          "Similarity is a ranking score, not a probability."),
                                  recommendation="No action needed. Spot-check the evidence frames before delivery.")
    best_frame = frames[best_i]
    evidence = [_evidence(best_frame, best_score, EvidenceRole.REEL, "Closest reel frame (not sufficient on its own)")]
    if best_score >= rules.threshold:
        if not scores.wins_contrast[best_i]:
            why = f"the closest frame ({best_frame['timestamp']:.1f}s) matched '{scores.best_rival[best_i]}' better than this requirement"
        else:
            longest = len(segments[0].frames) if segments else 1
            why = f"only {longest} supporting frame(s) were found where {needed} consecutive frames are required"
        return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.AMBIGUOUS, score=round(best_score, 4), evidence=evidence,
                                  actual=f"Possible match{where}, not confirmed",
                                  reason=f"Evidence is ambiguous: {why}.",
                                  recommendation="Watch the evidence frame and confirm manually, or recover clearer footage.")
    return VerificationResult(**base, status=Status.NEEDS_REVIEW, finding=Finding.NOT_DETECTED, score=round(best_score, 4), evidence=evidence,
                              actual=f"Not detected in sampled reel frames{where}",
                              reason=(f"No sampled frame reached the similarity threshold ({best_score:.2f} < {rules.threshold:.2f}). "
                                      "This is not proof the content is missing: the model or frame sampling may have missed it."),
                              recommendation="Check the reel yourself. If it is missing, use Recovery Studio to find it in your raw clips.")


def find_recovery(requirement: Requirement, raw_frames: list[dict], raw_embeddings: np.ndarray, prompt_embedding: np.ndarray,
                  rival_embeddings: np.ndarray | None, rivals: list[str], rules: EvidenceRules | None = None,
                  limit: int = 5, pad_seconds: float = 0.5) -> list[FrameEvidence]:
    """Ranked raw-clip segments that may contain the requirement, one per clip.

    Returns an empty list when nothing in the library clears the evidence rule:
    the UI then says no suitable footage was found rather than inventing one.
    """
    rules = rules or EvidenceRules()
    if not raw_frames:
        return []
    scores = score_frames(raw_embeddings, prompt_embedding, rival_embeddings, rivals)
    best_per_clip: dict[str, Segment] = {}
    for seg in supporting_segments(raw_frames, scores, rules.threshold, rules.segment_gap_seconds):
        clip = seg.frames[0].get("source_video_path") or ""
        if clip not in best_per_clip or seg.evidence_mass(rules.threshold) > best_per_clip[clip].evidence_mass(rules.threshold):
            best_per_clip[clip] = seg
    ranked = sorted(best_per_clip.values(), key=lambda s: (s.evidence_mass(rules.threshold), s.peak_score), reverse=True)[:limit]
    # Never suggest an interval past the end of a clip (last sampled frame
    # plus one sampling step, ~0.2 s at 5 fps).
    clip_end = {}
    for frame in raw_frames:
        clip = frame.get("source_video_path") or ""
        clip_end[clip] = max(clip_end.get(clip, 0.0), frame["timestamp"] + 0.2)
    out = []
    for rank, seg in enumerate(ranked, 1):
        peak = seg.frames[seg.peak_index]
        clip = peak.get("source_video_path") or ""
        start, end = max(0.0, seg.start - pad_seconds), min(seg.end + pad_seconds, clip_end.get(clip, seg.end + pad_seconds))
        out.append(_evidence(peak, seg.peak_score, EvidenceRole.RECOVERY_CANDIDATE,
                             f"Candidate {rank}: {Path(peak.get('source_video_path') or '').name}, {len(seg.frames)} supporting frame(s)",
                             (round(start, 2), round(end, 2))))
    return out


def find_text_recovery(target: str, raw_ocr: list[dict], threshold: int, limit: int = 5, pad_seconds: float = 0.5, gap: float = 1.5) -> list[FrameEvidence]:
    """Raw-clip intervals whose OCR text matches the required campaign text.

    Words read in separate boxes are joined per frame.  Exact-enough matches and
    clearly-recognisable decorative readings (most words matched) both count;
    either way the words were actually read, so the candidate is marked checked.
    """
    from video_engine.ocr import frame_texts, phrase_similarity, token_coverage
    by_clip_frames: dict[str, list[dict]] = {}
    for item in raw_ocr:
        by_clip_frames.setdefault(item.get("source_video_path") or "", []).append(item)
    matches = []
    for clip, items in by_clip_frames.items():
        paths = {round(i["timestamp"], 3): i.get("path") for i in items}
        for t, text in frame_texts(items).items():
            exact = phrase_similarity(target, text)
            cover = token_coverage(target, [text])
            if exact >= threshold or cover >= 0.6:
                matches.append({"timestamp": t, "text": text, "path": paths.get(t), "source_video_path": clip,
                                "how": "read exactly" if exact >= threshold else f"partly read ({cover:.0%} of the words)"})
    by_clip: dict[str, list[dict]] = {}
    for item in sorted(matches, key=lambda x: (x["source_video_path"], x["timestamp"])):
        by_clip.setdefault(item["source_video_path"], []).append(item)
    candidates = []
    for clip, items in by_clip.items():
        groups = [[items[0]]]
        for item in items[1:]:
            (groups[-1] if item["timestamp"] - groups[-1][-1]["timestamp"] <= gap else groups.append([]) or groups[-1]).append(item)
        candidates.append(max(groups, key=len))
    candidates.sort(key=lambda g: -len(g))
    out = []
    for rank, group in enumerate(candidates[:limit], 1):
        first = group[0]
        out.append(FrameEvidence(
            timestamp=first["timestamp"], path=first.get("path"), source_video_path=first["source_video_path"],
            role=EvidenceRole.RECOVERY_CANDIDATE, validated=True, validation=f"The words were {first['how']}: “{first['text']}”.",
            note=f"Candidate {rank}: {Path(first['source_video_path']).name}, text read as '{first['text']}'",
            interval_start=round(max(0.0, group[0]["timestamp"] - pad_seconds), 2), interval_end=round(group[-1]["timestamp"] + pad_seconds, 2),
        ))
    return out
