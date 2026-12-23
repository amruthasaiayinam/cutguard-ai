"""Smart Repair: insert recovered raw-clip footage into the finished reel.

What it does, in plain terms
----------------------------
* The finished reel's picture is cut at each chosen insertion point and the
  recovered clips are placed there.
* The reel's own soundtrack plays straight through, uninterrupted, so music
  never jumps.  When the new video is longer than the soundtrack, the music
  fades out gently at its natural end and the remaining seconds are silent.
* Inserted clips are converted to the reel's exact frame size, frame rate and
  colour format (filling the frame, never stretching), so the result plays as
  one continuous video.
* Nothing is changed in the original reel or raw clips; a new file is written.

Technically: one FFmpeg filter graph with one input per piece (each seeking
close to its start), ``trim``s the pieces exactly, normalises them (``scale``+``crop``, ``fps``, ``setsar``,
``format``), ``concat``s them, and maps the reel's audio with a fade-out and
``apad`` to the new duration.  H.264 CRF 18 + AAC 192k, ``+faststart``.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from recovery.clip_extractor import ffmpeg_executable
from video_engine.metadata import inspect_video


@dataclass
class Insertion:
    source_path: str
    start: float          # seconds in the source clip
    end: float
    at: float             # seconds in the finished reel where the clip goes
    label: str = ""
    requirement_ids: tuple[str, ...] = ()   # the checklist items this clip is added for

    @property
    def length(self) -> float:
        return max(0.0, self.end - self.start)


def _join_labels(a: str, b: str) -> str:
    """'Prep - cutting' + 'Prep - cooking' -> 'Prep - cutting + cooking'."""
    words_a, words_b = a.split(), b.split()
    n = 0
    while n < min(len(words_a), len(words_b)) - 1 and words_a[n] == words_b[n]:
        n += 1
    return f"{a} + {' '.join(words_b[n:])}" if n else f"{a} + {b}"


def add_insertion(insertions: list[Insertion], new: Insertion) -> str:
    """Add a clip without playing the same footage twice.

    * Same source, same spot, overlapping or touching: merged into one
      continuous piece (e.g. cutting then cooking from one take).
    * Same source, mostly the same footage elsewhere: skipped.
    * Same source, partly overlapping elsewhere: the repeated part is trimmed.
    Returns "added", "merged", "trimmed" or "skipped".
    """
    for i, old in enumerate(insertions):
        if old.source_path != new.source_path:
            continue
        overlap = min(old.end, new.end) - max(old.start, new.start)
        if abs(old.at - new.at) < 0.5 and overlap > -0.15:
            insertions[i] = Insertion(old.source_path, min(old.start, new.start), max(old.end, new.end), old.at, _join_labels(old.label, new.label),
                                      tuple(dict.fromkeys(old.requirement_ids + new.requirement_ids)))
            return "merged"
        if overlap > 0.5 * min(old.length, new.length):
            return "skipped"
        if overlap > 0:
            new = (Insertion(new.source_path, old.end, new.end, new.at, new.label, new.requirement_ids) if new.end > old.end
                   else Insertion(new.source_path, new.start, old.start, new.at, new.label, new.requirement_ids))
            if new.length < 0.3:
                return "skipped"
            insertions.append(new)
            return "trimmed"
    insertions.append(new)
    return "added"


@dataclass
class Segment:
    kind: str             # "reel" or "clip"
    start: float
    end: float
    source_path: str
    label: str = ""
    requirement_ids: tuple[str, ...] = ()

    @property
    def length(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class RepairPlan:
    reel_path: str
    reel_duration: float
    segments: list[Segment] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return sum(s.length for s in self.segments)

    @property
    def added_seconds(self) -> float:
        return sum(s.length for s in self.segments if s.kind == "clip")

    def inserted_moments(self) -> dict[str, list[tuple[float, float]]]:
        """Where each added clip plays in the fixed reel, per checklist item (for the re-check)."""
        out: dict[str, list[tuple[float, float]]] = {}
        t = 0.0
        for seg in self.segments:
            if seg.kind == "clip":
                for rid in seg.requirement_ids:
                    out.setdefault(rid, []).append((round(t, 3), round(t + seg.length, 3)))
            t += seg.length
        return out


def _without(a: float, b: float, drops: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of reel span [a, b] that are not left out."""
    pieces = [(a, b)]
    for s, e in sorted(drops):
        pieces = [q for p, r in pieces for q in ((p, min(r, s)), (max(p, e), r)) if q[1] - q[0] > 1e-3]
    return pieces


def plan(reel_path: str | Path, insertions: list[Insertion], reel_duration: float | None = None,
         drops: list[tuple[float, float]] | None = None) -> RepairPlan:
    """Lay out reel pieces and inserted clips in playback order.  ``drops``: spans of the
    reel (original reel time) left out to stay within the brand's length (see repair/fit.py)."""
    if reel_duration is None:
        reel_duration = float(inspect_video(reel_path).duration_seconds or 0)
    if reel_duration <= 0:
        raise ValueError("The finished reel's length could not be read.")
    for ins in insertions:
        if ins.end <= ins.start:
            raise ValueError(f"Clip '{Path(ins.source_path).name}' needs an end time after its start time.")
        if not Path(ins.source_path).is_file():
            raise FileNotFoundError(f"Raw clip not found: {Path(ins.source_path).name}")
    ordered = sorted(insertions, key=lambda i: min(max(i.at, 0.0), reel_duration))
    segments: list[Segment] = []
    cursor = 0.0
    for ins in ordered:
        at = round(min(max(ins.at, 0.0), reel_duration), 3)
        if at > cursor + 1e-3:
            segments += [Segment("reel", a, b, str(reel_path)) for a, b in _without(cursor, at, drops or [])]
        segments.append(Segment("clip", ins.start, ins.end, ins.source_path, ins.label, ins.requirement_ids))
        cursor = max(cursor, at)
    if reel_duration > cursor + 1e-3:
        segments += [Segment("reel", a, b, str(reel_path)) for a, b in _without(cursor, reel_duration, drops or [])]
    return RepairPlan(str(reel_path), reel_duration, segments)


def _even(value: int) -> int:
    return value - (value % 2)


def assemble(repair: RepairPlan, destination: str | Path, crf: int = 18, preset: str = "veryfast") -> Path:
    """Render the plan to a new MP4.  Raises RuntimeError with FFmpeg's message on failure."""
    meta = inspect_video(repair.reel_path)
    if not (meta.width and meta.height):
        raise RuntimeError("The finished reel's frame size could not be read.")
    width, height = _even(int(meta.width)), _even(int(meta.height))
    fps = meta.fps if meta.fps and 1 <= meta.fps <= 120 else 30.0
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    # One input per segment (each seeks close to its own start).  A single decoded reel
    # stream ``split`` into many branches silently dropped frames once several reel pieces
    # surrounded an inserted clip (the picture froze, then ran early); separate inputs keep
    # every piece frame-exact.
    command = [ffmpeg_executable(), "-y", "-v", "error"]
    graph: list[str] = []
    normalise = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                 f"setsar=1,fps={fps:.6f},format=yuv420p")
    for k, seg in enumerate(repair.segments):
        pre = max(0.0, seg.start - 1.0)          # fast seek to just before the piece, then trim exactly
        command += ["-ss", f"{pre:.3f}", "-i", seg.source_path]
        graph.append(f"[{k}:v]trim=start={seg.start - pre:.3f}:end={seg.end - pre:.3f},setpts=PTS-STARTPTS,{normalise}[v{k}]")
    n = len(repair.segments)
    graph.append("".join(f"[v{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0[vout]")

    total = repair.duration
    if meta.has_audio:
        command += ["-i", repair.reel_path]
        fade_start = max(0.0, min(repair.reel_duration, total) - 0.4)   # the music fades where it ends, or where the shorter video ends
        graph.append(f"[{n}:a]afade=t=out:st={fade_start:.3f}:d=0.4,apad=whole_dur={total:.3f},atrim=0:{total:.3f}[aout]")
    else:
        command += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        graph.append(f"[{n}:a]anull[aout]")
    command += ["-filter_complex", ";".join(graph), "-map", "[vout]", "-map", "[aout]",
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{total:.3f}", str(destination)]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"The fixed video could not be created: {done.stderr.strip()[-500:]}")
    return destination
