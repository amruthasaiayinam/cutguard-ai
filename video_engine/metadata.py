"""Measure a video file: duration, size, frame rate, container, codec, audio, rotation.

FFprobe is preferred.  Many Macs only have the FFmpeg binary that ships with
``imageio-ffmpeg`` (no FFprobe), so the same facts are read from ``ffmpeg -i``
in that case.  Both report real container/codec/audio details, so technical
checks never fall back to guessing from the file extension.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from schemas import VideoMetadata


def _from_ffprobe(path: Path, ffprobe: str) -> VideoMetadata:
    probe = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                           capture_output=True, text=True, check=True)
    data = json.loads(probe.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = any(s.get("codec_type") == "audio" for s in streams)
    a, b = (video.get("avg_frame_rate") or "0/1").split("/")
    rotation = int(next((x.get("rotation", 0) for x in video.get("side_data_list", []) if "rotation" in x), 0) or
                   int(float(video.get("tags", {}).get("rotate", 0))))
    width, height = video.get("width"), video.get("height")
    if abs(rotation) % 180 == 90:
        width, height = height, width
    duration = data.get("format", {}).get("duration")
    return VideoMetadata(path=str(path), duration_seconds=float(duration) if duration else None, width=width, height=height,
                         fps=float(a) / float(b) if float(b) else None, format_name=data.get("format", {}).get("format_name"),
                         codec=video.get("codec_name"), has_audio=audio, rotation=rotation)


_INPUT = re.compile(r"^Input #0, (?P<fmt>[^ ]+?), from ", re.M)
_DURATION = re.compile(r"Duration: (?P<h>\d+):(?P<m>\d+):(?P<s>[\d.]+)")
_VIDEO = re.compile(r"Stream #0:\d+.*?: Video: (?P<codec>[\w-]+).*?, (?P<w>\d{2,5})x(?P<h>\d{2,5})")
_FPS = re.compile(r"Stream #0:\d+.*?: Video: .*?(?P<fps>[\d.]+) (?:fps|tbr)")
_ROTATE = re.compile(r"(?:rotate\s*:\s*(?P<tag>-?\d+))|(?:rotation of (?P<matrix>-?[\d.]+) degrees)")


def parse_ffmpeg_banner(path: Path, text: str) -> VideoMetadata:
    """Read ``ffmpeg -i`` output (stderr) into the same fields FFprobe gives."""
    fmt = _INPUT.search(text)
    video = _VIDEO.search(text)
    if not (fmt and video):
        raise RuntimeError(f"FFmpeg could not read {path.name} as a video.")
    d = _DURATION.search(text)
    fps = _FPS.search(text)
    rot = _ROTATE.search(text)
    rotation = 0
    if rot:
        rotation = int(rot.group("tag")) if rot.group("tag") else int(round(float(rot.group("matrix"))))
    width, height = int(video.group("w")), int(video.group("h"))
    if abs(rotation) % 180 == 90:
        width, height = height, width
    return VideoMetadata(path=str(path), duration_seconds=(int(d.group("h")) * 3600 + int(d.group("m")) * 60 + float(d.group("s"))) if d else None,
                         width=width, height=height, fps=float(fps.group("fps")) if fps else None, format_name=fmt.group("fmt"),
                         codec=video.group("codec"), has_audio=bool(re.search(r"Stream #0:\d+.*?: Audio: ", text)), rotation=rotation)


def _from_ffmpeg(path: Path) -> VideoMetadata:
    from recovery.clip_extractor import ffmpeg_executable
    out = subprocess.run([ffmpeg_executable(), "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    return parse_ffmpeg_banner(path, out.stderr)  # ffmpeg exits 1 here ("no output file"); the banner is what we need


def inspect_video(path: str | Path) -> VideoMetadata:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        return _from_ffprobe(path, ffprobe)
    return _from_ffmpeg(path)
