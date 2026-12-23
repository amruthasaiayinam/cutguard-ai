import numpy as np

from video_engine.visual_embeddings import ClipRetriever


def test_ranked_candidates_returns_one_best_frame_per_source_clip():
    """Recovery suggestions must cover the gallery, not nearby frames of one clip."""
    retriever = object.__new__(ClipRetriever)
    retriever.text = lambda _prompt: np.array([1.0, 0.0])
    frames = [
        {"timestamp": 1.0, "source_video_path": "first.mov"},
        {"timestamp": 2.0, "source_video_path": "first.mov"},
        {"timestamp": 3.0, "source_video_path": "second.mov"},
    ]
    embeddings = np.array([[0.4, 0.0], [0.9, 0.0], [0.7, 0.0]])

    candidates = retriever.ranked_candidates("show the product", frames, embeddings)

    assert [item["frame"]["source_video_path"] for item in candidates] == ["first.mov", "second.mov"]
    assert candidates[0]["frame"]["timestamp"] == 2.0
