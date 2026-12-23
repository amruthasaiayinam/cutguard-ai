"""End-to-end checks on real video files (FFmpeg-generated), not mocks.

Covered: reel-only verification, recovery from the correct raw clip, frame-
accurate extraction, footage that was never filmed, the reel accidentally
uploaded as a raw clip, visually similar but different content, short actions,
dynamic technical checks, and text recovery from raw clips.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agents.coordinator import CutGuardCoordinator
from conftest import ColorEmbedder, copy_as, dominant_colours, make_clip
from recovery.clip_extractor import extract_clip, ffmpeg_executable
from schemas import EvidenceRole, Finding, RequirementType as T, Status
from video_engine.metadata import inspect_video


def run(reel, raw, requirements, ocr_reader=lambda frames: [], embedder=None, **kwargs):
    return CutGuardCoordinator(embedder=embedder or ColorEmbedder()).analyze(raw, reel, requirements, ocr_reader, **kwargs)


# A blurrier colour model in which orange frames score ~0.32 against "red",
# above the 0.27 threshold, mimicking CLIP rating similar content highly.
BLURRY = 150


def found(result) -> bool:
    """The visual model found it.  Without the optional vision check a CLIP-only match is reported
    as "likely" (the creator confirms it); with a clear vision "yes" it is a pass."""
    return result.status == Status.PASS or result.finding == Finding.LIKELY


def by_id(run_result):
    return {r.requirement_id: r for r in run_result.results}


def candidates(result):
    return [e for e in result.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE]


def test_reel_is_verified_without_any_raw_clips(media, requirement):
    reqs = [
        requirement("R1", T.VISUAL, "red product on the table"),
        requirement("R2", T.VISUAL, "green packaging close-up"),
        requirement("R3", T.DURATION, min_seconds=3, max_seconds=5),
        requirement("R4", T.ASPECT, aspect="9:16"),
        requirement("R5", T.FORMAT, extensions=["mp4", "mov"]),
    ]
    out = by_id(run(media["reel"], [], reqs))
    assert found(out["R1"]) and out["R1"].finding == Finding.LIKELY      # CLIP-only: "likely", the creator confirms
    # Present at 0–2 s in the reel; evidence frames come from the reel itself.
    assert all(e.role == EvidenceRole.REEL and e.timestamp < 2.1 for e in out["R1"].evidence)
    # Missing content is NOT a FAIL: absence of detection is not proof of absence.
    assert out["R2"].status == Status.NEEDS_REVIEW and out["R2"].finding == Finding.NOT_DETECTED
    assert candidates(out["R2"]) == []
    assert [out[k].status for k in ("R3", "R4", "R5")] == [Status.PASS] * 3


def test_missing_shot_is_found_in_the_correct_raw_clip_and_extracted(media, requirement, tmp_path):
    raw = [media["raw_blue"], media["raw_green"], media["raw_red"]]
    out = by_id(run(media["reel"], raw, [requirement("R1", T.VISUAL, "green packaging close-up")]))
    found = candidates(out["R1"])
    assert out["R1"].status == Status.NEEDS_REVIEW
    assert [Path(c.source_video_path).name for c in found] == ["IMG_0002.mov"]  # not the first upload
    best = found[0]
    # Green occupies 1–3 s of that clip; the suggestion pads by 0.5 s.
    assert 0.4 <= best.interval_start <= 1.1 and 2.7 <= best.interval_end <= 3.6

    clip = extract_clip(best.source_video_path, 1.0, 3.0, tmp_path / "recovered.mp4")
    duration = inspect_video(clip).duration_seconds
    assert abs(duration - 2.0) < 0.1
    # Frame-accurate: the first and last frames are green, not the black around it.
    assert set(dominant_colours(clip)) == {"green"}
    assert inspect_video(clip).has_audio is True


def test_footage_that_was_never_filmed_gets_no_invented_candidate(media, requirement):
    raw = [media["raw_blue"], media["raw_green"]]
    out = by_id(run(media["reel"], raw, [requirement("R1", T.VISUAL, "purple balloon")]))
    assert out["R1"].finding == Finding.NOT_DETECTED
    assert candidates(out["R1"]) == []
    assert "No suitable footage was found" in out["R1"].recommendation


def test_finished_reel_uploaded_as_raw_clip_is_excluded(media, requirement, tmp_path):
    duplicate = copy_as(media["reel"], tmp_path / "renamed copy of reel.mp4")
    result = run(media["reel"], [duplicate, media["raw_red"], media["raw_red"]], [requirement("R1", T.VISUAL, "yellow sign")])
    assert any("renamed copy of reel.mp4" in note and "identical" in note for note in result.excluded_sources)
    assert any("duplicate" in note for note in result.excluded_sources)
    assert len(result.raw_analyses) == 1
    for r in result.results:
        assert all("renamed copy" not in (e.source_video_path or "") for e in r.evidence)


def test_similar_but_different_content_does_not_pass(media, requirement, tmp_path):
    reel = make_clip(tmp_path / "orange reel.mp4", [("orange", 3)])
    reqs = [requirement("R1", T.VISUAL, "red strawberry"), requirement("R2", T.VISUAL, "orange juice")]
    out = by_id(run(reel, [media["raw_red"]], reqs, embedder=ColorEmbedder(BLURRY)))
    assert found(out["R2"])
    # Orange frames resemble red (score above threshold) but match the rival requirement better.
    assert out["R1"].status == Status.NEEDS_REVIEW and out["R1"].finding == Finding.AMBIGUOUS
    assert "orange juice" in out["R1"].reason
    assert Path(candidates(out["R1"])[0].source_video_path).name == "IMG_0003.mov"


def test_without_rival_requirements_similar_content_would_pass(media, requirement, tmp_path):
    """Documents why contrast prompts matter: one requirement alone has no rival."""
    reel = make_clip(tmp_path / "orange reel.mp4", [("orange", 3)])
    out = by_id(run(reel, [], [requirement("R1", T.VISUAL, "red strawberry")], embedder=ColorEmbedder(BLURRY)))
    assert found(out["R1"])


def test_brief_action_needs_more_evidence_than_a_brief_object(requirement, tmp_path):
    # 0.4 s of green: two frames at the 5 fps sampling rate.
    reel = make_clip(tmp_path / "flash.mp4", [("black", 1), ("green", 0.4), ("black", 1)])
    reqs = [requirement("R1", T.VISUAL, "green logo"), requirement("R2", T.ACTIVITY, "pouring green tea")]
    out = by_id(run(reel, [], reqs))
    assert found(out["R1"])
    assert out["R2"].status == Status.NEEDS_REVIEW and out["R2"].finding == Finding.AMBIGUOUS


def test_opening_requirement_only_counts_the_opening_window(media, requirement):
    reqs = [requirement("R1", T.OPENING, "yellow storefront", window_seconds=1.5),
            requirement("R2", T.OPENING, "red product", window_seconds=1.5)]
    out = by_id(run(media["reel"], [], reqs))
    assert out["R1"].finding == Finding.NOT_DETECTED  # yellow starts at 2 s
    assert found(out["R2"])


@pytest.mark.parametrize("parameters, expected", [
    ({"aspect": "16:9"}, Status.PASS), ({"aspect": "9:16"}, Status.FAIL), ({"aspect": "1:1"}, Status.FAIL),
    ({"orientation": "landscape"}, Status.PASS), ({}, Status.NEEDS_REVIEW),
])
def test_aspect_ratio_uses_the_approved_value(requirement, tmp_path, parameters, expected):
    reel = make_clip(tmp_path / "landscape.mp4", [("red", 1)], size=(640, 360))
    out = by_id(run(reel, [], [requirement("R1", T.ASPECT, **parameters)]))
    assert out["R1"].status == expected


def test_rotation_metadata_is_respected(requirement, tmp_path):
    stored = make_clip(tmp_path / "stored.mp4", [("red", 1)], size=(640, 360), audio=False)
    rotated = tmp_path / "rotated.mp4"
    # FFmpeg >= 6 sets display rotation with -display_rotation; older builds
    # (e.g. Ubuntu 22.04's 4.4) use the legacy "rotate" stream tag.
    ffmpeg = ffmpeg_executable()
    modern = subprocess.run([ffmpeg, "-y", "-v", "error", "-display_rotation", "90", "-i", str(stored), "-c", "copy", str(rotated)], capture_output=True)
    if modern.returncode != 0:
        subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(stored), "-c", "copy", "-metadata:s:v:0", "rotate=90", str(rotated)], check=True)
    out = by_id(run(rotated, [], [requirement("R1", T.ASPECT, aspect="9:16")]))
    assert out["R1"].status == Status.PASS, out["R1"].actual


def test_duration_bounds_and_renamed_container(requirement, tmp_path):
    reel = make_clip(tmp_path / "short.mp4", [("red", 2)])
    out = by_id(run(reel, [], [requirement("R1", T.DURATION, max_seconds=1.5), requirement("R2", T.DURATION, min_seconds=1.5)]))
    assert (out["R1"].status, out["R2"].status) == (Status.FAIL, Status.PASS)
    webm = tmp_path / "clip.webm"
    subprocess.run([ffmpeg_executable(), "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=360x640:d=1", "-c:v", "libvpx-vp9", str(webm)], check=True)
    disguised = copy_as(webm, tmp_path / "disguised.mp4")
    out = by_id(run(disguised, [], [requirement("R1", T.FORMAT, extensions=["mp4"])]))
    assert out["R1"].status == Status.FAIL and "container" in out["R1"].reason


def test_missing_campaign_text_is_searched_in_raw_clips(media, requirement):
    """OCR stand-in reads a slogan only on green frames, to test interval and clip identity."""
    import cv2
    from conftest import nearest_colour

    def fake_ocr(frames):
        hits = []
        for timestamp, path in frames:
            if nearest_colour(cv2.imread(str(path))[:, :, ::-1].reshape(-1, 3).mean(axis=0)) == "green":
                hits.append({"timestamp": timestamp, "path": str(path), "text": "Fresh Every Day!", "confidence": 0.9})
        return hits

    out = by_id(run(media["reel"], [media["raw_blue"], media["raw_green"]], [requirement("R1", T.TEXT, "Fresh every day")], ocr_reader=fake_ocr))
    assert out["R1"].status == Status.NEEDS_REVIEW and out["R1"].finding == Finding.NOT_DETECTED
    found = candidates(out["R1"])
    assert [Path(c.source_video_path).name for c in found] == ["IMG_0002.mov"]
    assert found[0].interval_start <= 1.1 and found[0].interval_end >= 2.7


def test_continuity_flags_content_removed_since_the_approved_baseline(media, requirement, tmp_path):
    baseline = make_clip(tmp_path / "approved v1.mp4", [("red", 2), ("green", 2)])
    out = by_id(run(media["reel"], [], [requirement("R1", T.VISUAL, "green packaging")], baseline_path=baseline))
    assert out["R1"].status == Status.NEEDS_REVIEW
    assert "approved baseline" in out["R1"].reason
    assert any(e.role == EvidenceRole.BASELINE for e in out["R1"].evidence)


def test_missing_visual_model_degrades_to_review_not_crash(media, requirement):
    from video_engine.visual_embeddings import ModelUnavailable

    class Broken:
        def embeddings(self, frames):
            raise ModelUnavailable("weights missing")

    coordinator = CutGuardCoordinator(embedder=Broken())
    result = coordinator.analyze([], media["reel"], [requirement("R1", T.VISUAL, "red product"), requirement("R2", T.ASPECT, aspect="9:16")], lambda f: [])
    out = by_id(result)
    assert out["R1"].status == Status.NEEDS_REVIEW and "Visual model unavailable" in out["R1"].reason
    assert out["R2"].status == Status.PASS


def test_evidence_points_at_the_strongest_match_not_the_longest(requirement, tmp_path):
    """Long run of similar content (orange) vs a shorter run of the real thing (red)."""
    reel = make_clip(tmp_path / "mixed.mp4", [("orange", 2), ("black", 1), ("red", 1)])
    out = by_id(run(reel, [], [requirement("R1", T.VISUAL, "red strawberry")], embedder=ColorEmbedder(BLURRY)))
    assert found(out["R1"])
    assert all(e.timestamp >= 3.0 for e in out["R1"].evidence), [e.timestamp for e in out["R1"].evidence]


def test_rerun_reuses_frames_so_ocr_cache_stays_valid(tmp_path):
    from agents.video_analysis_agent import VideoAnalysisAgent
    clip = make_clip(tmp_path / "reel.mp4", [("red", 1)])
    first = VideoAnalysisAgent().analyze(clip, "reel").frames
    stamps = {f["path"]: Path(f["path"]).stat().st_mtime_ns for f in first}
    second = VideoAnalysisAgent().analyze(clip, "reel").frames
    assert [f["path"] for f in second] == list(stamps)
    assert all(Path(p).stat().st_mtime_ns == t for p, t in stamps.items())
    # A different file version gets its own frames.
    make_clip(clip, [("blue", 1)])
    third = VideoAnalysisAgent().analyze(clip, "reel").frames
    assert Path(third[0]["path"]).parent != Path(first[0]["path"]).parent
