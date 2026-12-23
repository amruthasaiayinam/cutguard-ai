"""Download the CLIP and EasyOCR weights into CUTGUARD_MODEL_CACHE.

Run once at image build time (network on), never at request time.  Afterwards
the application loads both models offline.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["HF_HUB_OFFLINE"] = "0"

import config  # noqa: E402  (reads CUTGUARD_MODEL_CACHE)


def main() -> None:
    from huggingface_hub import snapshot_download
    # Weights may be published as safetensors or as pytorch_model.bin depending
    # on the revision; fetch either, but never the unused TF/Flax copies.
    path = snapshot_download(
        config.CLIP_MODEL_ID, revision=config.CLIP_MODEL_REVISION, cache_dir=str(config.HF_CACHE),
        allow_patterns=["*.json", "*.txt", "*.safetensors", "pytorch_model.bin"],
    )
    print(f"CLIP weights: {path}")
    import easyocr
    easyocr.Reader(["en"], gpu=False, model_storage_directory=str(config.EASYOCR_CACHE),
                   user_network_directory=str(config.EASYOCR_CACHE / "user_network"), download_enabled=True)
    print(f"EasyOCR weights: {config.EASYOCR_CACHE}")


if __name__ == "__main__":
    main()
