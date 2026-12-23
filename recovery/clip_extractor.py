from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def ffmpeg_executable() -> str:
    """Return a system FFmpeg binary or the project-local imageio fallback."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError(
            "FFmpeg is required to create recovery clips. Install `imageio-ffmpeg` "
            "in the CutGuard environment or add FFmpeg to PATH."
        ) from exc


def extract_clip(source: str, start: float, end: float, destination: Path) -> Path:
    """Cut [start, end] seconds from the *given* source file, frame-accurately.

    Stream copy (``-c copy``) can only start on a keyframe, so a clip could
    begin earlier than the creator chose, and copying some codecs (e.g. HEVC)
    into MP4 yields files that common players reject.  Re-encoding to H.264 at
    CRF 18 is visually near-lossless for social delivery and always playable.
    The source file is only read, never modified.
    """
    if start < 0:
        raise ValueError("Clip start cannot be negative.")
    if end <= start:
        raise ValueError("Clip end must be after its start.")
    if not Path(source).is_file():
        raise FileNotFoundError(f"Source clip not found: {Path(source).name}")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_executable(), "-y", "-v", "error",
        "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{end - start:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(destination),
    ]
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        raise RuntimeError(f"FFmpeg could not cut the clip: {completed.stderr.strip()[-400:]}")
    return destination
