"""CLIP code-path tests.

1. A tiny randomly initialised CLIP (built locally, no download) checks that
   ClipRetriever works with the installed PyTorch/Transformers versions:
   loading offline, batching, normalisation and output shapes.
2. With the real weights in the local cache (as on the development Mac or in
   the Docker image), real CLIP must rank the right raw clip first and the
   full pipeline must run on real video.  Skipped when weights are absent.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")

from conftest import make_clip  # noqa: E402


@pytest.fixture(scope="module")
def tiny_clip(tmp_path_factory):
    from transformers import CLIPConfig, CLIPImageProcessor, CLIPModel, CLIPProcessor, CLIPTokenizer
    root = tmp_path_factory.mktemp("tiny_clip")
    letters = "abcdefghijklmnopqrstuvwxyz"
    vocab = {"<|startoftext|>": 0, "<|endoftext|>": 1}
    for token in [*letters, *(c + "</w>" for c in letters)]:
        vocab[token] = len(vocab)
    (root / "vocab.json").write_text(json.dumps(vocab))
    (root / "merges.txt").write_text("#version: 0.2\n")
    tokenizer = CLIPTokenizer(str(root / "vocab.json"), str(root / "merges.txt"))
    images = CLIPImageProcessor(size={"shortest_edge": 32}, crop_size={"height": 32, "width": 32})
    CLIPProcessor(image_processor=images, tokenizer=tokenizer).save_pretrained(root)
    config = CLIPConfig(
        text_config={"vocab_size": len(vocab), "hidden_size": 32, "intermediate_size": 64, "num_hidden_layers": 1,
                     "num_attention_heads": 2, "max_position_embeddings": 32, "bos_token_id": 0, "eos_token_id": 1, "pad_token_id": 1},
        vision_config={"hidden_size": 32, "intermediate_size": 64, "num_hidden_layers": 1, "num_attention_heads": 2,
                       "image_size": 32, "patch_size": 8},
        projection_dim=16,
    )
    torch.manual_seed(0)
    CLIPModel(config).save_pretrained(root)
    return root


def test_clip_retriever_runs_with_installed_libraries(tiny_clip, tmp_path):
    from video_engine.visual_embeddings import ClipRetriever
    from agents.video_analysis_agent import VideoAnalysisAgent
    clip = make_clip(tmp_path / "reel.mp4", [("red", 1), ("blue", 1)])
    frames = VideoAnalysisAgent().analyze(clip, "reel").frames
    model = ClipRetriever(model_id=str(tiny_clip))
    images = model.embeddings(frames)
    texts = model.texts(["red cup", "blue cup"])
    assert images.shape == (len(frames), 16) and texts.shape == (2, 16)
    assert np.allclose(np.linalg.norm(images, axis=1), 1, atol=1e-4)
    assert np.allclose(np.linalg.norm(texts, axis=1), 1, atol=1e-4)
    assert model.embeddings([]).shape == (0, 16)


def test_missing_weights_raise_model_unavailable(tmp_path):
    from video_engine.visual_embeddings import ClipRetriever, ModelUnavailable
    with pytest.raises(ModelUnavailable):
        ClipRetriever(model_id=str(tmp_path / "nothing-here"))


def _real_clip():
    from video_engine.visual_embeddings import ClipRetriever, ModelUnavailable
    try:
        return ClipRetriever()
    except ModelUnavailable:
        return None


@pytest.fixture(scope="module")
def real_clip():
    model = _real_clip()
    if model is None:
        pytest.skip("real CLIP weights are not in the local model cache")
    return model


def test_real_clip_ranks_the_correct_raw_clip(real_clip, tmp_path):
    from agents.video_analysis_agent import VideoAnalysisAgent
    agent = VideoAnalysisAgent()
    frames = []
    for name, colour in (("a.mov", "blue"), ("b.mov", "green"), ("c.mov", "red")):
        frames += agent.analyze(make_clip(tmp_path / name, [(colour, 1)]), name).frames
    ranked = real_clip.ranked_candidates("a solid green screen", frames)
    assert Path(ranked[0]["frame"]["source_video_path"]).name == "b.mov"


def test_real_clip_full_pipeline_runs_on_real_video(real_clip, tmp_path, requirement):
    from agents.coordinator import CutGuardCoordinator
    from schemas import RequirementType as T
    reel = make_clip(tmp_path / "reel.mp4", [("red", 2), ("yellow", 2)])
    raw = make_clip(tmp_path / "raw.mov", [("green", 2)])
    run = CutGuardCoordinator(embedder=real_clip).analyze([raw], reel, [requirement("R1", T.VISUAL, "a solid green screen")], lambda f: [])
    result = run.results[0]
    # Whatever the verdict, it must be evidence-backed and never a FAIL for a visual check.
    assert result.status.value in ("PASS", "NEEDS_REVIEW") and result.evidence
