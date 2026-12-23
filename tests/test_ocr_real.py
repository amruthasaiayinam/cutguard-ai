"""Real EasyOCR on real video frames.  Skipped when OCR weights are not cached."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

easyocr = pytest.importorskip("easyocr")


@pytest.fixture(scope="module")
def reader_available():
    import config
    try:
        easyocr.Reader(["en"], gpu=False, model_storage_directory=str(config.EASYOCR_CACHE),
                       user_network_directory=str(config.EASYOCR_CACHE / "user_network"), download_enabled=False, verbose=False)
    except Exception:
        pytest.skip("EasyOCR weights are not in the local model cache")


def text_video(path: Path, text: str, seconds: float = 2) -> Path:
    from PIL import Image, ImageDraw, ImageFont
    from recovery.clip_extractor import ffmpeg_executable
    image = Image.new("RGB", (720, 1280), (250, 245, 235))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=72)
    draw.text((60, 560), text, fill=(20, 20, 20), font=font)
    png = path.with_suffix(".png")
    image.save(png)
    subprocess.run([ffmpeg_executable(), "-y", "-v", "error", "-loop", "1", "-i", str(png), "-t", str(seconds), "-r", "30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_campaign_text_is_read_from_the_reel(reader_available, tmp_path, requirement):
    from agents.coordinator import CutGuardCoordinator
    from schemas import RequirementType as T, Status
    from video_engine.ocr import read_frames
    reel = text_video(tmp_path / "reel.mp4", "FRESH EVERY DAY")
    run = CutGuardCoordinator().analyze([], reel, [requirement("R1", T.TEXT, "Fresh every day"), requirement("R2", T.TEXT, "Visit us tonight")], read_frames)
    out = {r.requirement_id: r for r in run.results}
    assert out["R1"].status == Status.PASS
    assert out["R2"].status == Status.NEEDS_REVIEW
