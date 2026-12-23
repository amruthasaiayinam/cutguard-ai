"""Smart Repair on real video: insert recovered footage, keep the reel's music."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from conftest import ColorEmbedder, dominant_colours, make_clip, nearest_colour
from recovery.clip_extractor import ffmpeg_executable
from repair.assembler import Insertion, assemble, plan
from repair.placement import shot_changes, suggest
from schemas import EvidenceRole, Finding, FrameEvidence, RequirementType as T, Status, VerificationResult
from video_engine.metadata import inspect_video


def colour_at(video: Path, seconds: float) -> str:
    import cv2
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok, f"no frame at {seconds}s"
    return nearest_colour(frame[:, :, ::-1].reshape(-1, 3).mean(axis=0))


def loudness(video: Path, start: float, end: float) -> float:
    out = subprocess.run([ffmpeg_executable(), "-v", "info", "-ss", str(start), "-t", str(end - start), "-i", str(video),
                          "-vn", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
    match = re.search(r"mean_volume: (-?[\d.]+) dB", out)
    return float(match.group(1)) if match else -999.0


def test_plan_orders_pieces_and_adds_lengths(media):
    p = plan(media["reel"], [Insertion(str(media["raw_green"]), 1.0, 2.0, at=2.0), Insertion(str(media["raw_blue"]), 0.0, 0.5, at=0.0)])
    assert [(s.kind, round(s.start, 2), round(s.end, 2)) for s in p.segments] == [
        ("clip", 0.0, 0.5), ("reel", 0.0, 2.0), ("clip", 1.0, 2.0), ("reel", 2.0, 4.0)]
    assert abs(p.duration - 5.5) < 1e-6 and abs(p.added_seconds - 1.5) < 1e-6


def test_inserted_clip_appears_in_place_and_music_keeps_playing(media, tmp_path):
    out = assemble(plan(media["reel"], [Insertion(str(media["raw_green"]), 1.0, 2.0, at=2.0)]), tmp_path / "fixed.mp4")
    meta = inspect_video(out)
    assert abs(meta.duration_seconds - 5.0) < 0.15 and (meta.width, meta.height) == (360, 640) and meta.has_audio
    assert [colour_at(out, t) for t in (1.0, 2.5, 3.5)] == ["red", "green", "yellow"]
    # The reel's tone keeps playing during the inserted clip (no cut in the music) ...
    assert loudness(out, 2.1, 2.9) > -40
    # ... and after the original soundtrack ends (4 s) the extra second is silent.
    assert loudness(out, 4.6, 4.95) < -60


def test_clips_with_other_size_and_frame_rate_are_matched_to_the_reel(tmp_path):
    reel = make_clip(tmp_path / "reel.mp4", [("red", 2)], size=(360, 640), fps=24)
    landscape = make_clip(tmp_path / "landscape.mov", [("blue", 2)], size=(640, 360), fps=60, audio=False)
    out = assemble(plan(reel, [Insertion(str(landscape), 0.0, 1.0, at=1.0)]), tmp_path / "fixed.mp4")
    meta = inspect_video(out)
    assert (meta.width, meta.height) == (360, 640) and abs(meta.fps - 24) < 0.1
    assert colour_at(out, 1.5) == "blue" and colour_at(out, 2.5) == "red"


def test_reel_without_audio_gets_a_silent_track(tmp_path, media):
    reel = make_clip(tmp_path / "silent.mp4", [("red", 1)], audio=False)
    out = assemble(plan(reel, [Insertion(str(media["raw_green"]), 1.0, 1.5, at=1.0)]), tmp_path / "fixed.mp4")
    assert inspect_video(out).has_audio and abs(inspect_video(out).duration_seconds - 1.5) < 0.15


def test_bad_insertions_are_rejected(media, tmp_path):
    with pytest.raises(ValueError):
        plan(media["reel"], [Insertion(str(media["raw_green"]), 2.0, 1.0, at=0)])
    with pytest.raises(FileNotFoundError):
        plan(media["reel"], [Insertion(str(tmp_path / "missing.mov"), 0, 1, at=0)])


def test_shot_changes_are_found_at_real_cuts(media):
    from agents.video_analysis_agent import VideoAnalysisAgent
    frames = VideoAnalysisAgent().analyze(media["reel"], "reel").frames
    cuts = shot_changes(frames)
    assert any(abs(c - 2.0) <= 0.25 for c in cuts) and len(cuts) <= 2


def _passed(rid, start, end):
    return VerificationResult(requirement_id=rid, status=Status.PASS, expected=rid, actual="", reason="", method="", recommendation="",
                              evidence=[FrameEvidence(timestamp=start, role=EvidenceRole.REEL, interval_start=start, interval_end=end)])


def test_placement_follows_the_brand_guide_order(requirement):
    reqs = [requirement("A", T.VISUAL, "coffee"), requirement("B", T.ACTIVITY, "cutting fruit"), requirement("C", T.VISUAL, "waffle"),
            requirement("D", T.OPENING, "storefront"), requirement("E", T.VISUAL, "dessert")]
    results = {"A": _passed("A", 3.0, 5.0), "C": _passed("C", 9.2, 12.0)}
    assert suggest(reqs[1], reqs, results, 18.0, cuts=[9.0, 14.0]).at == 9.0          # before the waffle, snapped to the cut
    assert suggest(reqs[3], reqs, results, 18.0).at == 0.0                            # opening: at the start
    assert suggest(reqs[4], reqs, results, 18.0).at == 12.0                           # after the last shown item
    assert suggest(reqs[4], reqs, {}, 18.0).at == 18.0                                # nothing shown: at the end


def test_nothing_is_placed_in_front_of_the_opening_shot(requirement):
    reqs = [requirement("L", T.VISUAL, "wall lettering"), requirement("O", T.OPENING, "storefront"), requirement("W", T.VISUAL, "waffle")]
    results = {"O": _passed("O", 0.0, 1.6), "W": _passed("W", 9.0, 12.0)}
    where = suggest(reqs[0], reqs, results, 18.0, cuts=[1.0, 2.6, 9.0])
    assert where.at >= 1.6 and where.at == 9.0          # after the opening, before the next shown item


def test_check_fix_recheck_round_trip(media, requirement, tmp_path):
    from agents.coordinator import CutGuardCoordinator
    reqs = [requirement("R1", T.VISUAL, "red product"), requirement("R2", T.VISUAL, "green packaging"), requirement("R3", T.DURATION, min_seconds=3, max_seconds=8)]
    coordinator = CutGuardCoordinator(embedder=ColorEmbedder())
    first = {r.requirement_id: r for r in coordinator.analyze([media["raw_blue"], media["raw_green"]], media["reel"], reqs, lambda f: []).results}
    assert first["R2"].status == Status.NEEDS_REVIEW
    candidate = next(e for e in first["R2"].evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE)
    where = suggest(reqs[1], reqs, first, 4.0)
    fixed = assemble(plan(media["reel"], [Insertion(candidate.source_video_path, candidate.interval_start, candidate.interval_end, where.at)]),
                     tmp_path / "fixed.mp4")
    again = {r.requirement_id: r for r in CutGuardCoordinator(embedder=ColorEmbedder()).analyze([], fixed, reqs, lambda f: []).results}
    assert again["R1"].finding == Finding.LIKELY and again["R2"].finding == Finding.LIKELY   # found; CLIP-only, so "likely"
    assert again["R3"].status == Status.PASS
    assert "green" in dominant_colours(fixed, samples=12)


def test_render_notes_warn_about_timing_silence_and_length(tmp_path):
    from repair.assembler import Insertion
    from repair.audio import render_notes, silent_spans
    ins = [Insertion("a.mov", 0, 2, 3.0, "Lettering"), Insertion("b.mov", 0, 1, 9.0, "Cooking")]
    notes = render_notes(ins, 10.0, True, [(6.0, 10.0)], max_seconds=12)
    text = " ".join(n.text for n in notes)
    assert "up to 3.0 s later" in text and "last 3.0 s" in text
    assert "Cooking plays at 0:11.0" in text                                    # 9 s + 2 s shift from the first clip
    assert [n.level for n in notes].count("confirm") == 1                       # 13 s > 12 s must be acknowledged
    assert any("Cooking plays" in n.text and "silent" in n.text for n in notes)       # lands after the music ends
    assert not any("Lettering plays" in n.text for n in notes)                        # 3–5 s has sound
    assert render_notes(ins, 10.0, False, [])[0].text.startswith("Your reel has no sound")
    assert render_notes([], 10.0, True, []) == []


def test_silent_spans_reads_real_audio(tmp_path):
    """1 s tone then 2 s of silence: the silent part is found, the tone is not."""
    import subprocess
    from recovery.clip_extractor import ffmpeg_executable
    from repair.audio import silent_spans
    out = tmp_path / "tone.mp4"
    subprocess.run([ffmpeg_executable(), "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1", "-f", "lavfi", "-i", "anullsrc=d=2",
                    "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=3", "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[a]",
                    "-map", "2:v", "-map", "[a]", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(out)], check=True)
    spans = silent_spans(out, 3.0)
    assert len(spans) == 1 and 0.9 <= spans[0][0] <= 1.2 and spans[0][1] >= 2.5


def test_same_take_is_merged_and_never_played_twice():
    from repair.assembler import Insertion, add_insertion
    ins = []
    assert add_insertion(ins, Insertion("take.mov", 0.7, 1.7, 6.0, "Cutting")) == "added"
    assert add_insertion(ins, Insertion("take.mov", 1.3, 2.7, 6.0, "Cooking")) == "merged"
    assert [(i.start, i.end, i.label) for i in ins] == [(0.7, 2.7, "Cutting + Cooking")]
    from repair.assembler import _join_labels
    assert _join_labels("Fresh strawberry preparation - cutting", "Fresh strawberry preparation - cooking") == "Fresh strawberry preparation - cutting + cooking"
    assert add_insertion(ins, Insertion("take.mov", 0.8, 2.6, 12.0, "Again")) == "skipped"
    assert add_insertion(ins, Insertion("take.mov", 2.2, 3.5, 12.0, "Pour")) == "trimmed"
    assert (ins[-1].start, ins[-1].end) == (2.7, 3.5)
    assert add_insertion(ins, Insertion("other.mov", 0.0, 1.0, 6.0, "Other")) == "added"


def test_candidate_padding_stays_inside_its_shot():
    from verification_engine.retrieval import snap_to_shot
    # cutting matched at 0.8–1.4 s, the take cuts to cooking at 1.6 s
    start, end = snap_to_shot(0.5, 1.7, 0.8, 1.4, [1.6])
    assert start == 0.5 and 1.4 <= end < 1.6
    # cooking matched at 1.6–2.4 s: padding must not reach back into cutting
    start, end = snap_to_shot(1.3, 2.7, 1.6, 2.4, [1.6])
    assert 1.5 <= start <= 1.6 and end == 2.7


def test_preview_is_exactly_the_chosen_part_even_within_one_second(tmp_path):
    """1.6–1.9 s used to crash the Fix screen (the player only takes whole seconds)."""
    from conftest import make_clip
    from repair.preview import preview_clip
    from video_engine.metadata import inspect_video
    clip = make_clip(tmp_path / "take.mp4", [("red", 1), ("green", 1), ("blue", 1)])
    out = preview_clip(clip, 1.6, 1.9, tmp_path / "previews")
    assert abs(inspect_video(out).duration_seconds - 0.3) < 0.12
    assert preview_clip(clip, 1.6, 1.9, tmp_path / "previews") == out          # cached, not re-cut


def test_fixed_reel_is_kept_within_the_brand_maximum_without_touching_brand_moments():
    from repair.fit import fit_to_length
    clip = Insertion("c.mov", 0.0, 1.5, at=4.0, label="Pour")
    # 10 s reel, shots every 2 s; 4-6 s shows a brand item.  1.5 s added, limit 10.5 s.
    fit = fit_to_length(10.0, [clip], [2.0, 4.0, 6.0, 8.0], 10.5, protected=[(4.0, 6.0)])
    assert fit.fits and fit.total <= 10.5 and fit.clip_seconds == 0                 # the reel's own filler made room
    assert fit.insertions[0].length == 1.5
    assert all(not (a < 6.0 and b > 4.0) for a, b in fit.drops)                     # the brand moment is untouched
    assert all(b in (2.0, 4.0, 8.0, 10.0) for _, b in fit.drops)                     # only shot tails are trimmed
    assert fit.shots == len(fit.drops) >= 2                                          # spread over several shots
    # not enough filler: the added clip is shortened too, but never below the recognisable minimum
    tight = fit_to_length(10.0, [clip], [2.0, 4.0, 6.0, 8.0], 10.0, protected=[(0.0, 4.0), (4.0, 8.0)])
    assert tight.fits and tight.clip_seconds > 0 and tight.insertions[0].length >= 0.8 - 1e-6
    # impossible: nothing more is cut, the creator decides
    stuck = fit_to_length(10.0, [clip], [], 9.0, protected=[(0.0, 10.0)])
    assert not stuck.fits and stuck.insertions[0].length == 1.5                  # kept whole
    # within the limit already: nothing changes
    assert fit_to_length(10.0, [clip], [2.0], 12.0).drops == []


def test_trimmed_reel_moments_are_left_out_and_the_music_fades_at_the_new_end(media, tmp_path):
    # reel: red 0-2 s, yellow 2-4 s.  Add 1 s of green at 2 s, leave out 1.5-2.0 and 3.5-4.0.
    p = plan(media["reel"], [Insertion(str(media["raw_green"]), 1.0, 2.0, at=2.0)], drops=[(1.5, 2.0), (3.5, 4.0)])
    assert [(s.kind, s.start, s.end) for s in p.segments] == [("reel", 0.0, 1.5), ("clip", 1.0, 2.0), ("reel", 2.0, 3.5)]
    out = assemble(p, tmp_path / "fit.mp4")
    meta = inspect_video(out)
    assert abs(meta.duration_seconds - 4.0) < 0.15 and meta.has_audio
    assert [colour_at(out, t) for t in (1.2, 1.9, 3.0)] == ["red", "green", "yellow"]
    assert loudness(out, 2.0, 3.0) > -40                                               # music plays straight through


def test_notes_say_what_was_trimmed_and_handle_a_silent_reel():
    from repair.audio import render_notes
    from repair.fit import fit_to_length
    ins = [Insertion("a.mov", 0, 1.0, 9.6, "Teddy bear dessert")]
    fit = fit_to_length(11.9, ins, [1.2, 2.1, 3.0, 3.9, 4.8, 5.7, 9.6], 12.0, protected=[(9.6, 10.5)])
    notes = render_notes(fit.insertions, 11.9, True, [], 9, 12, fit)
    text = " ".join(n.text for n in notes)
    assert "To stay within the brand's 12 s limit, CutGuard trims" in text
    assert not any(n.level == "confirm" for n in notes)                               # it fits: nothing to acknowledge
    assert "will be silent" not in text and " s earlier than before" in text         # shots trimmed before the clip
    quiet = render_notes(fit.insertions, 11.9, True, [(0.0, 11.9)], 9, 12, fit)
    assert any(n.text == "Your reel is silent, so the fixed reel will be silent too." for n in quiet)
    assert not any("music" in n.text for n in quiet)


def test_an_insert_between_several_trimmed_pieces_renders_frame_exact(tmp_path):
    """Regression: one decoded reel stream split into many pieces froze and ran early once
    several reel pieces surrounded an inserted clip.  Every piece must show its own colour."""
    reel = make_clip(tmp_path / "reel.mp4", [("red", 1), ("yellow", 1), ("blue", 1), ("white", 1), ("black", 1)])
    clip = make_clip(tmp_path / "clip.mov", [("green", 2)], audio=False)
    p = plan(reel, [Insertion(str(clip), 0.5, 1.1, at=1.0)], drops=[(1.7, 2.0), (2.7, 3.0), (3.7, 4.0)])
    # plays: red 0-1 | green 1-1.6 | yellow 1.6-2.3 | blue 2.3-3.0 | white 3.0-3.7 | black 3.7-4.7
    out = assemble(p, tmp_path / "fixed.mp4")
    assert abs(inspect_video(out).duration_seconds - 4.7) < 0.15
    assert [colour_at(out, t) for t in (0.5, 1.3, 1.9, 2.6, 3.4, 4.3)] == ["red", "green", "yellow", "blue", "white", "black"]


def test_the_plan_knows_where_each_added_clip_plays_for_the_recheck():
    from repair.assembler import add_insertion
    from repair.fit import fit_to_length
    ins = []
    add_insertion(ins, Insertion("a.mov", 0.0, 1.0, at=2.0, label="Pour", requirement_ids=("R2",)))
    add_insertion(ins, Insertion("a.mov", 1.0, 1.5, at=2.0, label="Pour more", requirement_ids=("R3",)))   # same take: merged
    fit = fit_to_length(6.0, ins, [1.0, 4.0], 6.0, protected=[])
    assert fit.insertions[0].requirement_ids == ("R2", "R3")
    from repair.assembler import RepairPlan, Segment
    layout = RepairPlan("reel.mp4", 6.0, [Segment("reel", 0, 2, "reel.mp4"), Segment("clip", 0, 1.5, "a.mov", "Pour", ("R2", "R3")),
                                          Segment("reel", 2, 6, "reel.mp4")])
    assert layout.inserted_moments() == {"R2": [(2.0, 3.5)], "R3": [(2.0, 3.5)]}
