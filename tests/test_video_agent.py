from pathlib import Path
from agents.video_analysis_agent import VideoAnalysisAgent

def test_timeline_slices_are_ordered():
    frames = [(0.0, Path("a.jpg")), (3.1, Path("b.jpg")), (6.2, Path("c.jpg"))]
    slices = VideoAnalysisAgent._timeline_slices(frames, 9.0)
    assert slices == [{"start": 0.0, "end": 3.1}, {"start": 3.1, "end": 6.2}, {"start": 6.2, "end": 9.0}]
