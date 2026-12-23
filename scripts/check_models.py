"""Offline self-check: exits non-zero unless CLIP and EasyOCR work without network.

Used as the last Docker build step and runnable on any host:
    python scripts/check_models.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["HF_HUB_OFFLINE"] = "1"


def main() -> int:
    import numpy as np
    from PIL import Image

    from video_engine.visual_embeddings import ClipRetriever, ModelUnavailable
    try:
        model = ClipRetriever()
    except ModelUnavailable as exc:
        print(f"FAIL: {exc}")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        red, blue = Path(tmp) / "red.jpg", Path(tmp) / "blue.jpg"
        Image.new("RGB", (224, 224), (220, 20, 20)).save(red)
        Image.new("RGB", (224, 224), (20, 20, 220)).save(blue)
        images = model.embeddings([{"path": str(red)}, {"path": str(blue)}])
        texts = model.texts(["a plain red square", "a plain blue square"])
    scores = images @ texts.T
    if not (np.allclose(np.linalg.norm(images, axis=1), 1, atol=1e-3) and scores[0, 0] > scores[0, 1] and scores[1, 1] > scores[1, 0]):
        print(f"FAIL: CLIP loaded but produced implausible scores {scores.round(3).tolist()}")
        return 1
    print(f"CLIP OK (red/blue sanity scores {scores.round(3).tolist()})")
    try:
        import config
        import easyocr
        easyocr.Reader(["en"], gpu=False, model_storage_directory=str(config.EASYOCR_CACHE),
                       user_network_directory=str(config.EASYOCR_CACHE / "user_network"), download_enabled=False)
        print("EasyOCR OK")
    except Exception as exc:
        print(f"FAIL: EasyOCR weights unavailable offline: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
