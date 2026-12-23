from types import SimpleNamespace

from agents.coordinator import CutGuardCoordinator
from schemas import Requirement, RequirementType, VideoMetadata


def test_coordinator_checks_finished_video_without_raw_gallery():
    coordinator = CutGuardCoordinator()
    calls = []

    def analyze(path, role, _progress):
        calls.append((str(path), role))
        return SimpleNamespace(
            frames=[], metadata=VideoMetadata(path=str(path)).model_dump(),
        )

    coordinator.video_agent.analyze = analyze
    coordinator.verification_agent.run = lambda *args, **kwargs: []
    requirement = Requirement(id="R1", type=RequirementType.VISUAL, description="show product", source_page=1, source_quote="show product", verification_method="visual", approved=True)
    result = coordinator.analyze([], "finished.mp4", [requirement], lambda _frames: [])
    assert calls == [("finished.mp4", "reel")]
    assert result.original_analysis is None
