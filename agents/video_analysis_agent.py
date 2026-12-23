"""Video-analysis agent: produces evidence, never compliance verdicts.

The coordinator can surface each emitted stage directly in the Streamlit progress UI.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from config import CACHE
from video_engine.frames import sample_frames
from video_engine.metadata import inspect_video

Progress = Callable[[str, float, str], None]

@dataclass
class VideoAnalysis:
    role: str
    video_path: str
    metadata: dict[str, Any]
    frames: list[dict[str, Any]]
    scenes: list[dict[str, float]]

    def model_dump(self) -> dict[str, Any]:
        return asdict(self)

class VideoAnalysisAgent:
    """Local-only worker for source and revision analysis.

    It keeps extraction distinct from matching/verification so an extraction failure
    cannot be silently converted to a non-compliance result.
    """
    name = "video-analysis-agent"

    def analyze(self, path: str | Path, role: str, progress: Progress | None = None) -> VideoAnalysis:
        source = Path(path)
        notify = progress or (lambda *_: None)
        notify("video_metadata", 0.15, f"Inspecting {role} delivery metadata")
        metadata = inspect_video(source)
        notify("video_sampling", 0.45, f"Sampling {role} frames for timestamped evidence")
        # Two different uploads named e.g. "final.mp4" never share (and
        # silently reuse) one frame cache directory.
        # Path + size + modification time: a replaced file gets a fresh directory.
        stat = source.stat()
        path_key = hashlib.sha1(f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:10]
        cache_dir = CACHE / "frames" / f"{role}_{source.stem}_{path_key}"
        frames = sample_frames(str(source), cache_dir)
        # A simple evidence timeline is intentionally not called a scene detector:
        # true scene segmentation belongs behind a PySceneDetect capability check.
        notify("video_timeline", 0.82, f"Indexing {len(frames)} timestamped {role} frames")
        scene_points = self._timeline_slices(frames, metadata.duration_seconds)
        notify("video_complete", 1.0, f"Completed {role} analysis")
        return VideoAnalysis(
            role=role,
            video_path=str(source),
            metadata=metadata.model_dump(),
            frames=[{"timestamp": timestamp, "path": str(frame), "source_video_path": str(source)} for timestamp, frame in frames],
            scenes=scene_points,
        )

    @staticmethod
    def _timeline_slices(frames: list[tuple[float, Path]], duration: float | None) -> list[dict[str, float]]:
        """A transparent sampling timeline, useful while PySceneDetect is optional."""
        if not frames:
            return []
        if not duration:
            duration = frames[-1][0]
        boundaries = [0.0]
        for timestamp, _ in frames:
            if timestamp - boundaries[-1] >= 3.0:
                boundaries.append(round(timestamp, 3))
        return [{"start": start, "end": round(boundaries[i + 1] if i + 1 < len(boundaries) else duration, 3)} for i, start in enumerate(boundaries)]
