"""Exact previews of the part of a clip the creator chose.

Streamlit's video player only takes whole-second start/end times, so a
1.6–1.9 s choice cannot be previewed in place (and is rejected outright).
Instead a small preview file of exactly that part is cut once and cached.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from recovery.clip_extractor import ffmpeg_executable


def preview_clip(source: str | Path, start: float, end: float, cache_dir: Path, height: int = 960) -> Path:
    source = Path(source)
    if end - start <= 0:
        raise ValueError("Choose a part of the clip that has some length.")
    stat = source.stat()
    key = hashlib.sha1(f"{source}|{stat.st_size}|{stat.st_mtime_ns}|{start:.2f}|{end:.2f}|{height}".encode()).hexdigest()[:16]
    target = cache_dir / f"preview_{key}.mp4"
    if target.exists() and target.stat().st_size > 0:
        return target
    cache_dir.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part.mp4")
    subprocess.run([ffmpeg_executable(), "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{end - start:.3f}",
                    "-vf", f"scale=-2:{height}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(partial)], check=True, capture_output=True)
    partial.replace(target)
    return target
