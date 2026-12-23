"""Deterministic checks routed from approved requirements.

Technical checks (duration, aspect ratio, file format) read their target values
from the approved requirement's ``parameters``; nothing assumes a particular
campaign's numbers.  When a requirement lacks a measurable value the result is
NEEDS_REVIEW, never a guessed PASS or FAIL.
"""
from __future__ import annotations

from pathlib import Path

import config
from schemas import Finding, FrameEvidence, EvidenceRole, Requirement, RequirementType, Status, VerificationResult, VideoMetadata
from video_engine.ocr import similarity

# Container names that ffprobe reports for each delivery extension.
_CONTAINERS = {"mp4": "mp4", "m4v": "mp4", "mov": "mov", "webm": "webm", "mkv": "matroska", "avi": "avi"}


def _result(req, status, actual, reason, method, evidence=None, score=None, recommendation="Review the requirement and revise the edit if needed.", finding=None):
    return VerificationResult(requirement_id=req.id, status=status, expected=req.description, actual=actual, reason=reason, method=method,
                              evidence=evidence or [], score=score, recommendation=recommendation, finding=finding)


def _unmeasurable(req, what: str) -> VerificationResult:
    return _result(req, Status.NEEDS_REVIEW, "Requirement has no measurable value", f"Edit the approved requirement to include {what}.",
                   "requirement validation", finding=Finding.NOT_CHECKED, recommendation=f"Add {what} on the Brand Guide tab, then re-run.")


def parse_ratio(value: str | None) -> float | None:
    if not value:
        return None
    for sep in (":", "x", "/"):
        if sep in str(value):
            try:
                w, h = (float(part) for part in str(value).split(sep, 1))
                return w / h if w > 0 and h > 0 else None
            except ValueError:
                return None
    return None


def check_duration(req: Requirement, meta: VideoMetadata) -> VerificationResult:
    lo, hi = req.parameters.get("min_seconds"), req.parameters.get("max_seconds")
    if lo is None and hi is None:
        return _unmeasurable(req, "a minimum and/or maximum duration in seconds")
    value = meta.duration_seconds
    if value is None:
        return _result(req, Status.NEEDS_REVIEW, "Unknown duration", "The video duration could not be measured.", "ffprobe", finding=Finding.NOT_CHECKED)
    ok = (lo is None or value >= float(lo)) and (hi is None or value <= float(hi))
    bounds = f"{lo:g}–{hi:g} s" if lo is not None and hi is not None else (f"at least {lo:g} s" if lo is not None else f"at most {hi:g} s")
    return _result(req, Status.PASS if ok else Status.FAIL, f"{value:.2f} seconds", f"Measured duration against {bounds}.", "ffprobe",
                   finding=Finding.SATISFIED if ok else Finding.VIOLATED,
                   recommendation="No action needed." if ok else f"Trim or extend the video to {bounds}.")


def check_aspect(req: Requirement, meta: VideoMetadata) -> VerificationResult:
    target = req.parameters.get("aspect")
    orientation = req.parameters.get("orientation")
    expected = parse_ratio(target)
    if expected is None and not orientation:
        return _unmeasurable(req, "an aspect ratio such as 9:16, 1:1 or 16:9")
    if not (meta.width and meta.height):
        return _result(req, Status.NEEDS_REVIEW, "Unknown dimensions", "Display dimensions could not be measured.", "ffprobe", finding=Finding.NOT_CHECKED)
    actual = meta.width / meta.height
    shown = f"{meta.width}×{meta.height} (ratio {actual:.3f})"
    if expected is not None:
        ok = abs(actual - expected) / expected <= config.ASPECT_TOLERANCE
        reason = f"Display ratio after rotation metadata compared with {target} ({expected:.3f}) within {config.ASPECT_TOLERANCE:.0%}."
        fix = f"Export the video at {target}."
    else:
        kind = "portrait" if actual < 0.98 else "landscape" if actual > 1.02 else "square"
        ok = kind == orientation
        reason = f"Measured orientation '{kind}' compared with required '{orientation}'."
        fix = f"Export the video in {orientation} orientation."
    return _result(req, Status.PASS if ok else Status.FAIL, shown, reason, "ffprobe", finding=Finding.SATISFIED if ok else Finding.VIOLATED,
                   recommendation="No action needed." if ok else fix)


def check_format(req: Requirement, meta: VideoMetadata) -> VerificationResult:
    allowed = [str(x).lower().lstrip(".") for x in req.parameters.get("extensions", []) if str(x).strip()]
    if not allowed:
        return _unmeasurable(req, "the accepted file formats (for example MP4, MOV)")
    suffix = Path(meta.path).suffix.lower().lstrip(".")
    listed = " or ".join(x.upper() for x in allowed)
    if suffix not in allowed:
        return _result(req, Status.FAIL, suffix.upper() or "Unknown", f"File extension is not one of {listed}.", "file inspection",
                       finding=Finding.VIOLATED, recommendation=f"Export as {listed}.")
    container = _CONTAINERS.get(suffix)
    if container and meta.format_name and container not in meta.format_name:
        return _result(req, Status.FAIL, f"{suffix.upper()} extension, {meta.format_name} container",
                       "The file extension does not match its actual container format.", "ffprobe", finding=Finding.VIOLATED,
                       recommendation=f"Re-export as a genuine {listed} file instead of renaming it.")
    return _result(req, Status.PASS, suffix.upper(), f"Extension and container are accepted ({listed}).", "file inspection + ffprobe",
                   finding=Finding.SATISFIED, recommendation="No action needed.")


def check_text(req: Requirement, ocr: list[dict] | None) -> VerificationResult:
    if ocr is None:
        return _result(req, Status.NEEDS_REVIEW, "OCR was not run", "Text verification needs local OCR evidence.", "ocr", finding=Finding.NOT_CHECKED)
    if not (req.target or "").strip():
        return _unmeasurable(req, "the exact campaign text")
    method = "easyocr + normalized fuzzy match"
    from video_engine.ocr import frame_texts, phrase_similarity, token_coverage
    joined = frame_texts(ocr)
    first_box = {}
    for x in ocr:
        first_box.setdefault(round(x["timestamp"], 3), x)
    # Compare against single boxes AND against each frame's words joined in reading order.
    scored = [(similarity(req.target, x["text"]), x) for x in ocr]
    scored += [(phrase_similarity(req.target, text), {**first_box[t], "text": text}) for t, text in joined.items()]
    best, item = max(scored, default=(0, None), key=lambda x: x[0])
    if item is not None and best >= config.TEXT_FUZZY_THRESHOLD:
        evidence = [FrameEvidence(timestamp=item["timestamp"], path=item["path"], note=item["text"], score=item["confidence"], role=EvidenceRole.REEL)]
        return _result(req, Status.PASS, item["text"], f"OCR matched the required text ({best}% similarity).", method, evidence, best,
                       finding=Finding.SATISFIED, recommendation="No action needed.")
    evidence = [FrameEvidence(timestamp=item["timestamp"], path=item["path"], note=f"Closest text read: {item['text']}", score=item["confidence"], role=EvidenceRole.REEL)] if item and best >= 50 else []
    partial = max(((token_coverage(req.target, [text]), t) for t, text in joined.items()), default=(0.0, None))
    if partial[0] >= 0.6:
        t = partial[1]
        frame = first_box[t]
        return _result(req, Status.NEEDS_REVIEW, f"Partly readable text at {t:.1f}s: “{joined[t]}”",
                       f"About {partial[0]:.0%} of the required words were read. Decorative lettering is often read imperfectly, so please confirm it.",
                       method, [FrameEvidence(timestamp=t, path=frame.get("path"), note=f"Text read: {joined[t]}", role=EvidenceRole.REEL)],
                       round(partial[0] * 100), finding=Finding.AMBIGUOUS, recommendation="Watch that moment and confirm the wording is correct.")
    return _result(req, Status.NEEDS_REVIEW, "Required text not detected in sampled frames",
                   f"Best OCR similarity was {best}% (threshold {config.TEXT_FUZZY_THRESHOLD}%). OCR can miss stylised or brief text, so this is not proof it is absent.",
                   method, evidence, best, finding=Finding.NOT_DETECTED,
                   recommendation="Check the reel. If the text is missing, add it or recover a clip that shows it.")


def verify(requirements: list[Requirement], revision: VideoMetadata, ocr: list[dict] | None = None) -> list[VerificationResult]:
    results = []
    for req in requirements:
        if not req.approved:
            results.append(_result(req, Status.NEEDS_REVIEW, "Awaiting requirement approval", "The creator must approve extracted requirements before verification.",
                                   "approval", finding=Finding.NOT_CHECKED))
        elif req.type == RequirementType.DURATION:
            results.append(check_duration(req, revision))
        elif req.type == RequirementType.ASPECT:
            results.append(check_aspect(req, revision))
        elif req.type == RequirementType.FORMAT:
            results.append(check_format(req, revision))
        elif req.type == RequirementType.TEXT:
            results.append(check_text(req, ocr))
        elif req.type == RequirementType.SUBJECTIVE:
            results.append(_result(req, Status.NEEDS_REVIEW, "Creative judgement required", "Subjective creative direction is not scored automatically.",
                                   "human review", finding=Finding.NOT_CHECKED, recommendation="Review this yourself against the brand's intent."))
        else:
            # Visual/action/opening requirements are filled in by the semantic
            # checker; this placeholder remains only if the visual model is unavailable.
            results.append(_result(req, Status.NEEDS_REVIEW, "Visual evidence not yet available", "Visual requirements need the local CLIP model or human review.",
                                   req.verification_method, finding=Finding.NOT_CHECKED))
    return results
