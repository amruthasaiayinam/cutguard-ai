"""What will happen to the sound, and to the length, before a fixed reel is rendered.

Smart Repair keeps the reel's own soundtrack playing straight through (the
music never jumps).  That has consequences the creator should hear about
*before* rendering:

* added clips play over the reel's music; their own sound is not used,
* everything after an added clip moves later, so beat-timed cuts drift,
* the music ends where the original reel ended, so the extra seconds at the
  end are silent,
* an added clip that lands where the reel itself is silent plays silently,
* the new length can break the brand's duration limit.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import config
from recovery.clip_extractor import ffmpeg_executable


@dataclass
class Note:
    level: str   # "info" | "warn" | "confirm" (confirm = must be acknowledged before rendering)
    text: str


def silent_spans(path: str | Path, duration: float, threshold_db: float = -45.0, min_seconds: float = 0.75) -> list[tuple[float, float]]:
    """Stretches of the reel whose sound is effectively silent (FFmpeg silencedetect)."""
    out = subprocess.run([ffmpeg_executable(), "-hide_banner", "-nostats", "-i", str(path), "-vn",
                          "-af", f"silencedetect=noise={threshold_db}dB:d={min_seconds}", "-f", "null", "-"],
                         capture_output=True, text=True)
    spans, start = [], None
    for kind, value in re.findall(r"silence_(start|end): (-?[\d.]+)", out.stderr):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            spans.append((start, float(value)))
            start = None
    if start is not None:
        spans.append((start, duration))
    return spans


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def _silent_share(a: float, b: float, spans: list[tuple[float, float]]) -> float:
    covered = sum(max(0.0, min(b, e) - max(a, s)) for s, e in spans)
    return covered / max(1e-6, b - a)


def render_notes(insertions, reel_duration: float, has_audio: bool | None, silent: list[tuple[float, float]],
                 min_seconds: float | None = None, max_seconds: float | None = None, fit=None) -> list[Note]:
    """Plain-language notes for the planned insertions (``Insertion`` objects with at/length/label).

    ``fit`` (repair/fit.py): reel spans left out and clip time taken to stay within the brand's length."""
    notes: list[Note] = []
    if not insertions:
        return notes
    ordered = sorted(insertions, key=lambda i: i.at)
    drops = sorted(fit.drops) if fit else []
    added = sum(i.length for i in ordered)
    dropped = sum(b - a for a, b in drops)
    total = reel_duration - dropped + added

    def shift_before(t: float) -> float:
        """How much later than in the original reel the picture at original time ``t`` now plays."""
        return sum(i.length for i in ordered if i.at < t - 1e-6) - sum(min(b, t) - a for a, b in drops if a < t)

    if fit and (fit.reel_seconds >= 0.05 or fit.clip_seconds >= 0.05):
        made = []
        if fit.reel_seconds >= 0.05:
            made.append(f"trims {fit.reel_seconds:.1f} s from the ends of {fit.shots} shot{'s' if fit.shots != 1 else ''} that don't show any brand item")
        if fit.clip_seconds >= 0.05:
            made.append(f"shortens the added clips by {fit.clip_seconds:.1f} s (each keeps at least {config.RECOVERY_MIN_SECONDS:g} s)")
        notes.append(Note("info", f"To stay within the brand's {max_seconds:g} s limit, CutGuard " + " and ".join(made) + "."))
    quiet = has_audio is not False and _silent_share(0.0, reel_duration, silent) >= 0.9
    if has_audio is False or quiet:
        notes.append(Note("warn", "Your reel has no sound, so the fixed reel will be silent too." if has_audio is False
                          else "Your reel is silent, so the fixed reel will be silent too."))
    else:
        notes.append(Note("info", "Your reel's music keeps playing under the added clips. The clips' own sound isn't used."))
        events = sorted([i.at for i in ordered] + [b for _, b in drops])
        shifts = [shift_before(t + 1e-3) for t in events]
        peak = max(shifts, key=abs)
        if abs(peak) >= 0.05:
            first = min([ordered[0].at] + [a for a, _ in drops])
            notes.append(Note("warn", f"From {_clock(first)} on, parts of the picture play up to {abs(peak):.1f} s "
                                      f"{'later' if peak > 0 else 'earlier'} than before, "
                                      "so cuts you timed to the beat won't line up with the music any more."))
        if total > reel_duration + 0.05:
            notes.append(Note("warn", f"Your music ends at {_clock(reel_duration)}, so the last {total - reel_duration:.1f} s of the fixed reel will be silent."))
        elif total < reel_duration - 0.05:
            notes.append(Note("info", f"Your music is cut to the new length and fades out at {_clock(total)}."))
        for ins in ordered:
            a = ins.at + shift_before(ins.at)               # where it plays in the new reel = which music it gets
            b = a + ins.length
            if a >= reel_duration or _silent_share(a, min(b, reel_duration), silent) >= 0.5:
                notes.append(Note("warn", f"{ins.label} plays at {_clock(a)}, where your reel has no sound, so it will be silent."))
    def secs(value: float, limit: float) -> str:
        return f"{value:.2f}" if abs(value - limit) < 0.1 else f"{value:.1f}"     # never "8.0 s, over the 8 s limit"
    if max_seconds is not None and total > max_seconds + 1e-6:
        notes.append(Note("confirm", f"The fixed reel will be {secs(total, max_seconds)} s, over the brand's {max_seconds:g} s limit."))
    if min_seconds is not None and total < min_seconds - 1e-6:
        notes.append(Note("confirm", f"The fixed reel will be {secs(total, min_seconds)} s, under the brand's {min_seconds:g} s minimum."))
    return notes
