from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field

class Status(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    NEEDS_REVIEW = "NEEDS_REVIEW"

class RequirementType(str, Enum):
    VISUAL = "visual_presence"
    ACTIVITY = "preparation_activity"
    TEXT = "text_presence"
    OPENING = "opening_content"
    DURATION = "duration"
    ASPECT = "aspect_ratio"
    FORMAT = "file_format"
    SUBJECTIVE = "subjective"
    UNSUPPORTED = "unsupported"

class Requirement(BaseModel):
    id: str
    type: RequirementType
    description: str
    target: str | None = None
    mandatory: bool = True
    source_page: int
    source_quote: str
    verification_method: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    approved: bool = False

class VideoMetadata(BaseModel):
    path: str
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    format_name: str | None = None
    codec: str | None = None
    has_audio: bool | None = None
    rotation: int = 0

class Finding(str, Enum):
    """What the evidence actually showed, finer-grained than the 3-way status.

    Status stays PASS / FAIL / NEEDS_REVIEW for delivery decisions.  Finding
    tells the creator *why* a result needs review: something was not detected
    (absence is never proof that it is missing) versus conflicting evidence.
    """
    SATISFIED = "satisfied"          # sufficient positive evidence
    VIOLATED = "violated"            # a measured value breaks the requirement
    NOT_DETECTED = "not_detected"    # nothing supporting was found in sampled frames
    AMBIGUOUS = "ambiguous"          # some evidence, but not enough to decide
    LIKELY = "likely"                # the visual model found it, but nothing verified the details: please confirm
    NOT_CHECKED = "not_checked"      # unapproved, subjective, or tooling unavailable


class EvidenceRole(str, Enum):
    REEL = "reel"                              # a frame from the finished reel
    RECOVERY_CANDIDATE = "recovery_candidate"  # a raw-clip segment that may contain the content
    BASELINE = "baseline"                      # a frame from an earlier approved edit


class FrameEvidence(BaseModel):
    timestamp: float
    path: str | None = None
    source_video_path: str | None = None
    note: str | None = None
    score: float | None = None
    role: EvidenceRole | None = None
    # Suggested source interval for recovery candidates (seconds in the source clip).
    interval_start: float | None = None
    interval_end: float | None = None
    # Recovery candidates only: True = confirmed (OCR read the words, or the
    # consent-gated vision check said yes); None = not checked; False never
    # survives (rejected candidates are removed).  ``validation`` explains it.
    validated: bool | None = None
    validation: str | None = None

class VerificationResult(BaseModel):
    requirement_id: str
    status: Status
    expected: str
    actual: str
    reason: str
    method: str
    evidence: list[FrameEvidence] = Field(default_factory=list)
    recommendation: str
    score: float | None = None
    finding: Finding | None = None

class Revision(BaseModel):
    id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    video_hash: str
    guide_hash: str
    results: list[VerificationResult]
