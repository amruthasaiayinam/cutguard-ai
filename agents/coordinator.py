from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agents.requirements_agent import RequirementsAgent
from agents.video_analysis_agent import VideoAnalysisAgent
from agents.verification_agent import VerificationAgent
from schemas import Requirement, VerificationResult, VideoMetadata

Progress = Callable[[str, str, float, str], None]


@dataclass
class CoordinatorRun:
    requirements: list[Requirement] = field(default_factory=list)
    results: list[VerificationResult] = field(default_factory=list)
    original_analysis: object | None = None      # first raw clip analysed (kept for older callers)
    revision_analysis: object | None = None      # the finished reel
    ocr: list[dict] | None = None
    raw_analyses: list[object] = field(default_factory=list)
    excluded_sources: list[str] = field(default_factory=list)


def file_sha256(path: str | Path) -> str:
    """Content hash, streamed so large uploads are never loaded into memory."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def library_without_reel(reel_path: str | Path, raw_paths: list[str | Path]) -> tuple[list[Path], list[str]]:
    """Drop raw clips that are byte-identical to the reel, and duplicate clips.

    If the finished reel sits in its own source library, every requirement
    "finds" itself and recovery suggestions point back at the reel.
    """
    reel_hash = file_sha256(reel_path)
    seen: set[str] = set()
    kept: list[Path] = []
    excluded: list[str] = []
    for path in raw_paths:
        digest = file_sha256(path)
        if digest == reel_hash:
            excluded.append(f"{Path(path).name} (identical to the finished reel)")
        elif digest in seen:
            excluded.append(f"{Path(path).name} (duplicate raw clip)")
        else:
            seen.add(digest)
            kept.append(Path(path))
    return kept, excluded


class CutGuardCoordinator:
    """Coordinates small local agents through typed, inspectable data only."""

    def __init__(self, embedder=None):
        self.requirements_agent = RequirementsAgent()
        self.video_agent = VideoAnalysisAgent()
        self.verification_agent = VerificationAgent(embedder=embedder)

    def parse_pages(self, pages: list[dict], progress: Progress | None = None) -> list[Requirement]:
        requirements, events = self.requirements_agent.run_pages(pages)
        if progress:
            for event in events:
                progress("Requirements agent", event.state.upper(), event.progress, event.message)
        return requirements

    def analyze(self, original_path: str | Path | list[str | Path] | None, revision_path: str | Path, requirements: list[Requirement],
                ocr_reader: Callable[[list], list[dict]], progress: Progress | None = None, allow_external_vision: bool = False,
                baseline_path: str | Path | None = None, look_at: dict[str, list[tuple[float, float]]] | None = None) -> CoordinatorRun:
        """Verify one finished reel; raw clips (``original_path``) are optional.

        ``original_path`` keeps its historical name for compatibility: it is the
        raw-clip library used only for recovery search.
        """
        publish = progress or (lambda *_: None)
        from document_engine.targets import repair_targets
        requirements = repair_targets(requirements)   # checklists saved before the guard existed are repaired too

        def video_progress(stage: str, percent: float, message: str) -> None:
            publish("Video analysis agent", "DONE" if percent == 1 else "RUNNING", percent, message)

        if original_path is None:
            raw_paths: list = []
        elif isinstance(original_path, (list, tuple)):
            raw_paths = list(original_path)
        else:
            raw_paths = [original_path]
        raw_paths, excluded = library_without_reel(revision_path, raw_paths) if raw_paths else ([], [])
        for note in excluded:
            publish("Coordinator", "RUNNING", 0.04, f"Excluded from raw-clip library: {note}")
        publish("Coordinator", "RUNNING", 0.05, f"Checking the finished reel; {len(raw_paths)} raw clip(s) available for recovery")

        reel = self.video_agent.analyze(revision_path, "reel", video_progress)
        raw = [self.video_agent.analyze(path, f"raw_{index + 1}", video_progress) for index, path in enumerate(raw_paths)]
        raw_frames = [frame for analysis in raw for frame in analysis.frames]
        baseline_frames = None
        if baseline_path is not None:
            baseline_frames = self.video_agent.analyze(baseline_path, "baseline", video_progress).frames

        ocr: list[dict] | None = []
        if any(item.type.value == "text_presence" and item.approved for item in requirements):
            publish("Video analysis agent", "RUNNING", 0.6, "Reading text from timestamped reel frames")
            try:
                ocr = ocr_reader([(frame["timestamp"], Path(frame["path"])) for frame in reel.frames])
            except RuntimeError as exc:
                ocr = None
                publish("Video analysis agent", "ERROR", 0.62, f"OCR unavailable: {exc}. Text requirements need review.")
        metadata = VideoMetadata.model_validate(reel.metadata)
        results = self.verification_agent.run(
            requirements, metadata, ocr, raw_frames, reel.frames,
            lambda stage, percent, message: publish("Verification agent", "DONE" if percent == 1 else "RUNNING", percent, message),
            allow_external_vision=allow_external_vision, ocr_reader=ocr_reader, baseline_frames=baseline_frames,
            look_at=look_at,
        )
        publish("Coordinator", "DONE", 1.0, "All agents returned typed evidence")
        return CoordinatorRun(requirements=requirements, results=results, original_analysis=raw[0] if raw else None,
                              revision_analysis=reel, ocr=ocr, raw_analyses=raw, excluded_sources=excluded)
