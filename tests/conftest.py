"""Shared helpers for tests that use real video files.

Videos are generated with FFmpeg so every test exercises genuine decoding,
frame sampling, metadata probing and cutting.  ``ColorEmbedder`` stands in for
CLIP with a transparent rule (a frame "shows" a colour word when its pixels
are that colour), so the evidence, timing and recovery logic can be tested
deterministically on any machine.  The real CLIP model is exercised separately
in ``test_clip_model.py`` whenever its weights are present locally.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

import config  # noqa: F401  (sets offline model-hub mode before any model library loads)

from recovery.clip_extractor import ffmpeg_executable

PALETTE = {
    "red": (255, 0, 0), "orange": (255, 140, 0), "yellow": (255, 255, 0), "green": (0, 200, 0),
    "blue": (0, 0, 255), "purple": (128, 0, 160), "black": (0, 0, 0), "white": (255, 255, 255),
}
NAMES = list(PALETTE)


def make_clip(path: Path, segments: list[tuple[str, float]], size: tuple[int, int] = (360, 640), fps: int = 30,
              audio: bool = True, extra: list[str] | None = None) -> Path:
    """Concatenate solid-colour segments, e.g. [("red", 2), ("yellow", 2)]."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    inputs: list[str] = []
    for colour, seconds in segments:
        r, g, b = PALETTE[colour]
        inputs += ["-f", "lavfi", "-i", f"color=c=0x{r:02x}{g:02x}{b:02x}:s={w}x{h}:r={fps}:d={seconds}"]
    n = len(segments)
    graph = "".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]"
    total = sum(s for _, s in segments)
    cmd = [ffmpeg_executable(), "-y", "-v", "error", *inputs]
    if audio:
        cmd += ["-f", "lavfi", "-t", str(total), "-i", "sine=frequency=440:sample_rate=44100"]
    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if audio:
        cmd += ["-map", f"{n}:a", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", str(fps * 4), *(extra or []), str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


def dominant_colours(video: Path, samples: int = 5) -> list[str]:
    """Decode the video with OpenCV and name the colour of evenly spaced frames."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    names = []
    for index in np.linspace(0, max(0, count - 1), samples).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(index))
        ok, frame = cap.read()
        if ok:
            names.append(nearest_colour(frame[:, :, ::-1].reshape(-1, 3).mean(axis=0)))
    cap.release()
    return names


def nearest_colour(rgb) -> str:
    return min(NAMES, key=lambda name: float(np.linalg.norm(np.array(PALETTE[name], float) - np.asarray(rgb, float))))


class ColorEmbedder:
    """CLIP stand-in: embeddings are soft colour memberships, L2-normalised."""

    def __init__(self, sharpness: float = 40.0):
        self.sharpness = sharpness
        self.palette = np.array([PALETTE[n] for n in NAMES], dtype=float)

    def _soft(self, rgb) -> np.ndarray:
        distance = np.linalg.norm(self.palette - np.asarray(rgb, float), axis=1)
        weights = np.exp(-distance / self.sharpness)
        return weights / np.linalg.norm(weights)

    def embeddings(self, frames: list[dict]) -> np.ndarray:
        import cv2
        rows = []
        for frame in frames:
            image = cv2.imread(frame["path"])
            rows.append(self._soft(image[:, :, ::-1].reshape(-1, 3).mean(axis=0)))
        return np.array(rows).reshape(len(rows), len(NAMES))

    def texts(self, prompts: list[str]) -> np.ndarray:
        rows = []
        for prompt in prompts:
            found = [n for n in NAMES if re.search(rf"\b{n}\b", prompt.lower())]
            vec = np.zeros(len(NAMES))
            if found:
                vec[NAMES.index(found[0])] = 1.0
            else:
                vec[:] = 1.0 / np.sqrt(len(NAMES))
            rows.append(vec)
        return np.array(rows)

    def text(self, prompt: str) -> np.ndarray:
        return self.texts([prompt])[0]


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Keep frame caches per test so nothing leaks between tests."""
    import config
    import agents.video_analysis_agent as video_agent
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(config, "CACHE", cache)
    monkeypatch.setattr(video_agent, "CACHE", cache)
    yield


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """A small creator project: one finished reel and several raw clips."""
    root = tmp_path_factory.mktemp("media")
    return {
        # Finished vertical reel: red product, then a yellow sign.
        "reel": make_clip(root / "final reel.mp4", [("red", 2), ("yellow", 2)]),
        # Raw clips.  Only raw_green contains the missing green shot.
        "raw_blue": make_clip(root / "IMG_0001.mov", [("blue", 3)]),
        "raw_green": make_clip(root / "IMG_0002.mov", [("black", 1), ("green", 2), ("black", 1)]),
        "raw_red": make_clip(root / "IMG_0003.mov", [("white", 1), ("red", 2)]),
        "root": root,
    }


@pytest.fixture
def requirement():
    from schemas import Requirement, RequirementType

    def build(rid: str, rtype: RequirementType, target: str | None = None, **parameters) -> Requirement:
        return Requirement(id=rid, type=rtype, description=target or rtype.value, target=target, source_page=1,
                           source_quote=target or rtype.value, verification_method="test", parameters=parameters, approved=True)
    return build


def copy_as(src: Path, dst: Path) -> Path:
    shutil.copyfile(src, dst)
    return dst
