"""Local CLIP embeddings.  Scores rank evidence; they are never probabilities.

Anything that exposes ``embeddings(frames)`` and ``texts(prompts)`` returning
L2-normalised numpy rows can stand in for :class:`ClipRetriever`.  Tests use
that seam to exercise real video decoding and timing logic with a small,
deterministic embedder, while the CLIP path itself is tested whenever the
model weights are available locally.
"""
from __future__ import annotations

import os

import numpy as np
from PIL import Image

from config import CLIP_MODEL_ID, CLIP_MODEL_REVISION, HF_CACHE

os.environ.setdefault("HF_HOME", str(HF_CACHE))
# Workers are built with the weights preloaded.  Offline mode prevents a failed
# Hub lookup from delaying (or silently degrading) every creator job.
os.environ.setdefault("HF_HUB_OFFLINE", "1")


class ModelUnavailable(RuntimeError):
    """Raised when the visual model cannot be loaded from the local cache."""


class ClipRetriever:
    def __init__(self, model_id: str = CLIP_MODEL_ID, revision: str | None = CLIP_MODEL_REVISION):
        try:
            import torch
            from transformers import CLIPModel, CLIPProcessor
        except ImportError as exc:
            raise ModelUnavailable("PyTorch and Transformers are required for visual checks.") from exc
        self.torch = torch
        try:
            kwargs = {"cache_dir": str(HF_CACHE), "local_files_only": True}
            if revision:
                kwargs["revision"] = revision
            self.processor = CLIPProcessor.from_pretrained(model_id, **kwargs)
            self.model = CLIPModel.from_pretrained(model_id, **kwargs).eval()
        except Exception as exc:  # missing weights, corrupt cache, offline Hub
            raise ModelUnavailable(
                f"CLIP model '{model_id}' is not available in the local model cache ({HF_CACHE})."
            ) from exc

    @staticmethod
    def _normalise(value) -> np.ndarray:
        # Newer Transformers versions may return a model-output object.
        value = getattr(value, "pooler_output", value)
        value = value / value.norm(dim=-1, keepdim=True)
        return value.cpu().numpy()

    def embeddings(self, frames: list[dict]) -> np.ndarray:
        if not frames:
            return np.zeros((0, self.model.config.projection_dim), dtype=np.float32)
        rows = []
        with self.torch.no_grad():
            for start in range(0, len(frames), 16):
                images = [Image.open(item["path"]).convert("RGB") for item in frames[start:start + 16]]
                batch = self.processor(images=images, return_tensors="pt")
                rows.append(self._normalise(self.model.get_image_features(**batch)))
        return np.vstack(rows)

    def texts(self, prompts: list[str]) -> np.ndarray:
        with self.torch.no_grad():
            batch = self.processor(text=prompts, return_tensors="pt", padding=True, truncation=True)
            return self._normalise(self.model.get_text_features(**batch))

    def text(self, prompt: str) -> np.ndarray:
        return self.texts([prompt])[0]

    def ranked_candidates(self, prompt: str, frames: list[dict], embeddings=None, limit: int = 5) -> list[dict]:
        """Best frame per source clip, so suggestions cover the whole gallery."""
        if not frames:
            return []
        embeddings = self.embeddings(frames) if embeddings is None else embeddings
        scores = embeddings @ self.text(prompt)
        best_by_source: dict[str, tuple[float, dict]] = {}
        for score, frame in zip(scores, frames):
            source = frame.get("source_video_path", "")
            if source not in best_by_source or float(score) > best_by_source[source][0]:
                best_by_source[source] = (float(score), frame)
        ranked = sorted(best_by_source.values(), key=lambda item: item[0], reverse=True)[:limit]
        return [{"frame": frame, "score": score} for score, frame in ranked]
