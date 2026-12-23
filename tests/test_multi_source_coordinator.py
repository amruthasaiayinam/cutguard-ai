from types import SimpleNamespace

from agents.coordinator import CutGuardCoordinator
from schemas import Requirement, RequirementType, VideoMetadata


def requirement():
    return Requirement(id="R001", type=RequirementType.ACTIVITY, description="prepare product", target="person preparing product", source_page=1, source_quote="prepare product", verification_method="visual_retrieval", approved=True)


def test_coordinator_combines_all_source_clip_frames(tmp_path):
    a, b, edit = (tmp_path / "source-a.mov", tmp_path / "source-b.mov", tmp_path / "edit.mov")
    for path in (a, b, edit):
        path.write_bytes(path.name.encode())
    coordinator = CutGuardCoordinator()
    calls = []

    def analyze(path, role, _progress):
        calls.append((str(path), role))
        return SimpleNamespace(
            frames=[{"timestamp": 1.0, "path": f"{path}.jpg", "source_video_path": str(path)}],
            metadata=VideoMetadata(path=str(path)).model_dump(),
        )

    captured = {}
    coordinator.video_agent.analyze = analyze
    coordinator.verification_agent.run = lambda requirements, metadata, ocr, sources, revision, progress, **_options: captured.update(sources=sources) or []
    coordinator.analyze([a, b], edit, [requirement()], lambda _frames: [])

    assert calls == [(str(edit), "reel"), (str(a), "raw_1"), (str(b), "raw_2")]
    assert [frame["source_video_path"] for frame in captured["sources"]] == [str(a), str(b)]
