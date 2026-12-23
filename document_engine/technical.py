"""Generic extraction of measurable delivery values from guideline wording.

Shared by the OpenAI path and the local fallback parser so both produce the
same machine-checkable parameters.  Nothing here knows about any brand.
"""
from __future__ import annotations

import re

from schemas import RequirementType

VIDEO_EXTENSIONS = ("mp4", "mov", "m4v", "webm", "mkv", "avi")
_NUM = r"(\d+(?:\.\d+)?)"
_SEC = r"(?:seconds?|secs?|s)\b"
_RATIO = re.compile(r"\b(\d{1,2})\s*[:x/]\s*(\d{1,2})\b")
_ASPECT_CONTEXT = ("aspect", "ratio", "vertical", "horizontal", "portrait", "landscape", "square", "orientation", "frame size")
_FORMAT_CONTEXT = ("format", "deliver", "export", "file", "upload", "submit", "container")


def duration_parameters(text: str) -> dict | None:
    low = text.lower()
    m = re.search(rf"{_NUM}\s*(?:[–-]|to|and)\s*{_NUM}\s*{_SEC}", low)
    if m:
        lo, hi = sorted((float(m.group(1)), float(m.group(2))))
        return {"min_seconds": lo, "max_seconds": hi}
    m = re.search(rf"(?:under|up to|no longer than|maximum(?: of)?|max\.?|at most|not exceed(?:ing)?|shorter than)\s*{_NUM}\s*{_SEC}", low)
    if m:
        return {"max_seconds": float(m.group(1))}
    m = re.search(rf"(?:at least|minimum(?: of)?|min\.?|no shorter than|longer than)\s*{_NUM}\s*{_SEC}", low)
    if m:
        return {"min_seconds": float(m.group(1))}
    return None


def aspect_parameters(text: str) -> dict | None:
    low = text.lower()
    if not any(word in low for word in _ASPECT_CONTEXT):
        return None
    m = _RATIO.search(low)
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
        return {"aspect": f"{int(m.group(1))}:{int(m.group(2))}"}
    for word, orientation in (("vertical", "portrait"), ("portrait", "portrait"), ("horizontal", "landscape"), ("landscape", "landscape"), ("square", "square")):
        if re.search(rf"\b{word}\b", low):
            return {"orientation": orientation}
    return None


def format_parameters(text: str) -> dict | None:
    low = text.lower()
    found = [ext for ext in VIDEO_EXTENSIONS if re.search(rf"\b{ext}\b", low)]
    if found and any(word in low for word in _FORMAT_CONTEXT):
        return {"extensions": found}
    return None


def opening_window(text: str) -> float | None:
    m = re.search(rf"(?:first|opening|within the first)\s*{_NUM}\s*{_SEC}", text.lower())
    return float(m.group(1)) if m else None


def classify_technical(text: str) -> tuple[RequirementType, dict] | None:
    """Return a measurable technical type and its parameters, if the text states one."""
    low = text.lower()
    # A time range only describes the *video's length* when the wording says
    # so, and not when it locates a moment ("reference segment 4 to 8 seconds").
    about_length = re.search(r"\b(duration|length|long|runtime|run time|video|reel|clip|post|deliverable)\b", low)
    locates_moment = re.search(r"\b(segment|reference|scene|timestamp|at \d|from \d+(?:\.\d+)?\s*(?:s|sec))", low)
    if about_length and not locates_moment and opening_window(text) is None:
        params = duration_parameters(text)
        if params:
            return RequirementType.DURATION, params
    params = aspect_parameters(text)
    if params:
        return RequirementType.ASPECT, params
    params = format_parameters(text)
    if params:
        return RequirementType.FORMAT, params
    return None
