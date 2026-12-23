from document_engine.requirement_parser import parse_requirements
from video_engine.ocr import normalize, similarity
from schemas import VideoMetadata, Requirement, RequirementType, Status
from verification_engine.engine import verify
from reporting.report_generator import evidence_timeline

def test_text_normalization():
    assert normalize("Sweet Coffee. Sweet Moments!") == "sweet coffee sweet moments"
    assert similarity("Sweet Coffee. Sweet Moments.", "sweet coffee sweet moments") == 100

def test_duration_check():
    req=Requirement(id="R001",type=RequirementType.DURATION,description="15 to 25 seconds",source_page=1,source_quote="15 to 25 seconds",verification_method="metadata",parameters={"min_seconds":15,"max_seconds":25},approved=True)
    result=verify([req],VideoMetadata(path="test.mp4",duration_seconds=20))[0]
    assert result.status == Status.PASS

def test_parser_preserves_source_quote():
    parsed=parse_requirements([{"page":3,"text":"The video must be between 15 and 25 seconds."}])
    assert parsed[0].source_page == 3 and "15" in parsed[0].source_quote

def test_evidence_timeline_is_time_sorted():
    from schemas import VerificationResult, FrameEvidence
    result=VerificationResult(requirement_id="R001",status=Status.PASS,expected="x",actual="x",reason="x",method="x",recommendation="x",evidence=[FrameEvidence(timestamp=2),FrameEvidence(timestamp=1)])
    assert [x["timestamp"] for x in evidence_timeline([result])] == [1,2]


def test_time_ranges_that_locate_a_moment_are_not_duration_rules():
    from document_engine.technical import classify_technical
    from schemas import RequirementType as T
    assert classify_technical("Required visual scene: Fresh fruit cutting, reference segment 4 to 8 seconds.") is None
    assert classify_technical("The video must be between 15 and 25 seconds.") == (T.DURATION, {"min_seconds": 15.0, "max_seconds": 25.0})
    assert classify_technical("Duration 15–25 seconds") == (T.DURATION, {"min_seconds": 15.0, "max_seconds": 25.0})
    assert classify_technical("Keep the reel under 60 seconds.") == (T.DURATION, {"max_seconds": 60.0})
    assert classify_technical("Show the logo within the first 3 seconds.") is None
    assert classify_technical("Aspect ratio 4:5 portrait") == (T.ASPECT, {"aspect": "4:5"})
    assert classify_technical("Export as a square video.") is None or classify_technical("Export as a square video.")[0] == T.ASPECT
    assert classify_technical("Deliver as WEBM or MP4 file.") == (T.FORMAT, {"extensions": ["mp4", "webm"]})


def test_decorative_text_is_recognised_from_separate_ocr_boxes():
    from video_engine.ocr import phrase_similarity, token_coverage, frame_texts
    boxes = [{"timestamp": 2.0, "text": t, "box": [[x, 10], [x + 50, 10], [x + 50, 40], [x, 40]], "confidence": .5}
             for x, t in ((0, "'Sweel"), (60, "Swect"), (120, "Coffee"), (180, "Momenls"))]
    joined = frame_texts(boxes)[2.0]
    assert joined == "'Sweel Swect Coffee Momenls"
    assert token_coverage("Sweet Coffee. Sweet Moments.", [joined]) >= 0.6       # recognisable decorative reading
    assert token_coverage("Visit our new store", [joined]) < 0.45                   # unrelated wording is not
    assert phrase_similarity("Fresh every day", "OPEN fresh every day 9AM") >= 85   # phrase inside longer text


def test_partly_readable_text_needs_review_instead_of_missing():
    from verification_engine.engine import check_text
    from schemas import Requirement, RequirementType as T, Finding
    req = Requirement(id="R1", type=T.TEXT, description="tagline", target="Sweet Coffee. Sweet Moments.", source_page=1, source_quote="q", verification_method="ocr", approved=True)
    ocr = [{"timestamp": 2.0, "path": "f.jpg", "text": t, "confidence": .5, "box": [[x, 10], [x + 50, 10], [x + 50, 40], [x, 40]]}
           for x, t in ((0, "Sweel"), (60, "Swect"), (120, "Coffee"), (180, "Momenls"))]
    assert check_text(req, ocr).finding == Finding.AMBIGUOUS
    assert check_text(req, [{"timestamp": 1.0, "path": "f.jpg", "text": "Grand opening", "confidence": .9}]).finding == Finding.NOT_DETECTED


def test_vision_validation_removes_rejected_candidates_and_marks_confirmed(monkeypatch, tmp_path):
    """A 'no' from the vision model drops a candidate; 'yes' marks it checked; nothing is sent without consent."""
    import numpy as np
    from agents.verification_agent import VerificationAgent
    from schemas import EvidenceRole, FrameEvidence, VerificationResult, Status, Finding
    from verification_engine.retrieval import Pool, RetrievalRules
    import video_engine.vision_reasoner as vr
    frames = [{"timestamp": t, "path": str(tmp_path / f"{t}.jpg"), "source_video_path": c} for c in ("a.mov", "b.mov") for t in (0.0, 0.5, 1.0)]
    agent = VerificationAgent.__new__(VerificationAgent)
    agent._retrieval = (Pool(frames, np.zeros((6, 2))), list(range(6)), RetrievalRules(), {})
    cand = lambda clip: FrameEvidence(timestamp=0.0, source_video_path=clip, role=EvidenceRole.RECOVERY_CANDIDATE, interval_start=0.0, interval_end=1.0)
    def fresh():
        return {"R1": VerificationResult(requirement_id="R1", expected="matcha", status=Status.NEEDS_REVIEW, finding=Finding.NOT_DETECTED,
                                         actual="", reason="", method="", recommendation="", evidence=[cand("a.mov"), cand("b.mov")])}
    from schemas import Requirement, RequirementType as T
    req = Requirement(id="R1", type=T.ACTIVITY, description="Iced matcha preparation", source_page=1, source_quote="q", verification_method="clip", approved=True)
    sent = []
    monkeypatch.setattr(vr, "validate_sequence", lambda text, paths: (sent.append(paths), ("no", "pistachio dessert") if "a.mov" in paths[0] or "/0.0" in paths[0] and not sent[1:] else ("yes", "whisking matcha"))[1])
    by_id = fresh()
    agent._validate_with_vision([req], by_id, lambda *a: None, allowed=False)
    assert sent == [] and len(by_id["R1"].evidence) == 2                       # no consent -> nothing sent, nothing changed
    calls = iter([("no", "pistachio dessert"), ("yes", "whisking matcha")])
    monkeypatch.setattr(vr, "validate_sequence", lambda text, paths: next(calls))
    agent._validate_with_vision([req], by_id, lambda *a: None, allowed=True)
    assert [e.source_video_path for e in by_id["R1"].evidence] == ["b.mov"]
    assert by_id["R1"].evidence[0].validated is True


def test_ffmpeg_banner_gives_real_container_codec_audio_and_rotation():
    from pathlib import Path
    from video_engine.metadata import parse_ffmpeg_banner
    banner = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'reel.mov':
  Duration: 00:00:18.17, start: 0.000000, bitrate: 46001 kb/s
  Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), yuv420p(tv, bt709), 3840x2160, 45800 kb/s, 29.97 fps, 30 tbr, 600 tbn (default)
    Side data:
      displaymatrix: rotation of -90.00 degrees
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, stereo, fltp, 191 kb/s (default)"""
    m = parse_ffmpeg_banner(Path("reel.mov"), banner)
    assert (m.format_name, m.codec, m.has_audio, m.width, m.height, m.rotation) == ("mov,mp4,m4a,3gp,3g2,mj2", "hevc", True, 2160, 3840, -90)
    assert abs(m.duration_seconds - 18.17) < 1e-6 and abs(m.fps - 29.97) < 1e-6
    silent = parse_ffmpeg_banner(Path("a.webm"), "Input #0, matroska,webm, from 'a.webm':\n  Duration: N/A\n  Stream #0:0: Video: vp9 (Profile 0), yuv420p(tv), 360x640, SAR 1:1 DAR 9:16, 30 fps, 30 tbr, 1k tbn")
    assert (silent.format_name, silent.codec, silent.has_audio, silent.duration_seconds) == ("matroska,webm", "vp9", False, None)


def test_closer_look_confirms_moves_or_withdraws_a_reel_verdict():
    from agents.verification_agent import VerificationAgent
    from schemas import EvidenceRole, FrameEvidence, VerificationResult, Status, Finding
    def result(status, finding):
        return VerificationResult(requirement_id="R5", expected="coffee", status=status, finding=finding, actual="", reason="", method="clip",
                                  recommendation="", evidence=[FrameEvidence(timestamp=10.4, role=EvidenceRole.REEL, interval_start=10.4, interval_end=10.8)])
    moments = [(10.4, 10.8, ["a.jpg"]), (8.2, 8.8, ["b.jpg"])]
    answers = {"a.jpg": ("no", "chocolate sauce on a plate"), "b.jpg": ("yes", "espresso machine pouring coffee")}
    asked = lambda text, paths: answers[paths[0]]
    r = result(Status.PASS, Finding.SATISFIED)                       # CLIP pointed at the wrong moment
    VerificationAgent._confirm_reel_item(r, moments, asked, "Coffee preparation")
    assert r.status == Status.PASS and "8.2" in r.actual and r.evidence[-1].validated
    r = result(Status.NEEDS_REVIEW, Finding.AMBIGUOUS)               # CLIP unsure, vision sees it
    VerificationAgent._confirm_reel_item(r, moments, asked, "Coffee preparation")
    assert r.status == Status.PASS
    r = result(Status.PASS, Finding.SATISFIED)                       # every moment is a clear no
    VerificationAgent._confirm_reel_item(r, moments, lambda t, p: ("no", "a dessert"), "Coffee preparation")
    assert r.status == Status.NEEDS_REVIEW and r.finding == Finding.AMBIGUOUS
    r = result(Status.PASS, Finding.SATISFIED)                       # unsure never changes a verdict
    VerificationAgent._confirm_reel_item(r, moments, lambda t, p: ("unsure", "too dark"), "Coffee preparation")
    assert r.status == Status.PASS


def test_sibling_items_each_get_their_own_shot_and_are_contrasted_for_the_vision_check():
    """Two sub-items of one parent ("prep - cutting" / "prep - cooking"): a shot both match
    goes to the one it matches better, the other gets its own next shot; the vision question
    names the sibling so it can say no to it."""
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from verification_engine.retrieval import Pool, RetrievalRules, Scores, assign, sibling_rivals, vision_text
    def req(rid, desc, target):
        return Requirement(id=rid, type=T.VISUAL, description=desc, target=target, source_page=1, source_quote="q", verification_method="clip", approved=True)
    cut, cook = req("A", "Prep - cutting", "Fruit being cut"), req("B", "Prep - cooking", "Fruit being prepared")
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "take.mov"} for t in range(10)]
    #            cutting shot (0.0-0.8): cooking text scores slightly higher | cooking shot (1.2-1.8)
    a = np.array([.30, .31, .31, .30, .30, .10, .29, .30, .30, .29])
    b = np.array([.31, .32, .32, .31, .31, .10, .34, .35, .35, .34])
    scores = Scores(["A", "B"], np.stack([a, b], 1), np.eye(2, dtype=bool), np.array([[1, .94], [.94, 1]]))
    pool = Pool(frames, np.zeros((10, 2)), {"take.mov": [1.2]})
    got = assign([cut, cook], pool, scores, list(range(10)), RetrievalRules(floor=0.28))
    assert (got["B"][0].start, got["B"][0].end) == (1.2, 1.8)        # cooking keeps the cooking shot
    assert (got["A"][0].start, got["A"][0].end) == (0.0, 0.8)        # cutting gets the cutting shot, not nothing
    rivals = sibling_rivals(cut, [cut, cook], scores, RetrievalRules())
    assert rivals == ["Prep - cooking"]
    assert "different checklist item from: Prep - cooking" in vision_text(cut, rivals)
    assert vision_text(cut) == "Prep - cutting (Fruit being cut)"


def test_crossed_visual_phrases_are_swapped_back_and_instruction_words_dropped():
    from schemas import Requirement, RequirementType as T
    from document_engine.targets import repair_targets, visual_phrase
    def req(rid, desc, target):
        return Requirement(id=rid, type=T.VISUAL, description=desc, target=target, source_page=1, source_quote=desc, verification_method="clip", approved=True)
    fixed = repair_targets([req("R4", "Show iced matcha clearly, including its mixing moment.", "coffee being dispensed"),
                            req("R5", "Show the coffee machine dispensing coffee into a cup.", "green iced matcha being mixed"),
                            req("R6", "Show the finished waffle.", "plated waffle")])
    assert [r.target for r in fixed] == ["green iced matcha being mixed", "coffee being dispensed", "plated waffle"]
    lone = repair_targets([req("R1", "Show the storefront sign.", "people dancing")])[0]
    assert lone.target == "the storefront sign"                                   # unrelated phrase -> own wording
    assert visual_phrase("Include a clear close-up of the finished plated waffle.") == "a close-up of the finished plated waffle"
    assert visual_phrase("Show the café or its atmosphere within the first 3 seconds.") == "the café or its atmosphere"


def test_fast_montage_stays_one_moment_but_a_clearly_stronger_shot_stands_alone():
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from verification_engine.retrieval import Pool, RetrievalRules, Scores, candidate_runs
    q = Requirement(id="A", type=T.VISUAL, description="x", source_page=1, source_quote="q", verification_method="clip", approved=True)
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "c.mov"} for t in range(8)]
    rules = RetrievalRules(floor=0.28, low=0.26, anchor=0.29, shot_join=0.03)
    # three 0.4 s cooking shots, only one frame above the floor: one moment (hysteresis + montage)
    montage = np.array([[.267], [.264], [.273], [.278], [.274], [.301], [.10], [.10]])
    got = candidate_runs(q, Pool(frames, np.zeros((8, 1)), {"c.mov": [0.4, 0.8, 1.2]}), Scores(["A"], montage, np.eye(1, dtype=bool), np.eye(1)), list(range(8)), rules, share_siblings=True)
    assert [(r.start, r.end) for r in got] == [(0.0, 1.0)]
    # weak look-alike shot (0.27) next to a strong shot (0.33): the strong one is its own moment
    pair = np.array([[.272], [.271], [.270], [.33], [.335], [.34], [.10], [.10]])
    got = candidate_runs(q, Pool(frames, np.zeros((8, 1)), {"c.mov": [0.6]}), Scores(["A"], pair, np.eye(1, dtype=bool), np.eye(1)), list(range(8)), rules, share_siblings=True)
    assert (got[0].start, got[0].end) == (0.6, 1.0)
    # strict (reel) mode: nothing below the floor counts
    assert candidate_runs(q, Pool(frames, np.zeros((8, 1)), {"c.mov": [0.4, 0.8, 1.2]}), Scores(["A"], montage, np.eye(1, dtype=bool), np.eye(1)), list(range(8)), rules) == []


def test_rotated_phrases_are_reassigned_and_nested_items_may_share_footage():
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from document_engine.targets import repair_targets
    from verification_engine.retrieval import Pool, RetrievalRules, Scores, assign, nested_items
    def req(rid, desc, target):
        return Requirement(id=rid, type=T.VISUAL, description=desc, target=target, source_page=1,
                           source_quote="Required in final Reel.", verification_method="clip", approved=True)
    rotated = [req("A", "Show fresh strawberries being cut or prepared.", "café atmosphere"),
               req("B", "Show iced matcha preparation moments clearly.", "fresh strawberries being cut"),
               req("C", "Show the finished strawberry waffle.", "green iced matcha being mixed"),
               req("D", "Show the café or its atmosphere.", "finished plated waffle")]
    assert [r.target for r in repair_targets(rotated)] == ["fresh strawberries being cut", "green iced matcha being mixed",
                                                            "finished plated waffle", "café atmosphere"]
    small = req("S", "Show fresh strawberries being cut or prepared.", "x")
    big = req("L", "Include fresh strawberry cutting/preparation and the cooking or sauce-making moment.", "y")
    other = req("O", "Show the coffee machine dispensing coffee.", "z")
    nested = nested_items([small, big, other], ["S", "L", "O"])
    assert nested[0, 1] and nested[1, 0] and not nested[0, 2]
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "take.mov"} for t in range(6)]
    raw = np.array([[.30, .32, .10]] * 6)          # the take matches both strawberry items (L a bit more)
    scores = Scores(["S", "L", "O"], raw, np.eye(3, dtype=bool), np.array([[1, .95, .5], [.95, 1, .5], [.5, .5, 1]]), nested)
    got = assign([small, big, other], Pool(frames, np.zeros((6, 3))), scores, list(range(6)), RetrievalRules())
    assert got["S"] and got["L"] and not got["O"]   # both strawberry items are offered the take; coffee is not


def test_recovered_footage_is_whole_shots_long_enough_to_recognise():
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from verification_engine.retrieval import Pool, RetrievalRules, Scores, candidate_runs, to_evidence
    q = Requirement(id="A", type=T.ACTIVITY, description="x", source_page=1, source_quote="q", verification_method="clip", approved=True)
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "take.mov"} for t in range(14)]   # 0.0–2.6 s
    # shots: 0–0.4 lettering | 0.4–1.6 cutting | 1.6–2.0 cooking | 2.0–2.8 cooking
    a = np.array([.10, .10, .26, .27, .27, .28, .28, .29, .22, .22, .22, .22, .22, .22])
    pool = Pool(frames, np.zeros((14, 1)), {"take.mov": [0.4, 1.6, 2.0]})
    scores = Scores(["A"], a[:, None], np.eye(1, dtype=bool), np.eye(1))
    rules = RetrievalRules()
    runs = candidate_runs(q, pool, scores, list(range(14)), rules, share_siblings=True)
    assert runs, "a solid core (1.0–1.4 s above the floor) with weaker edges is still a moment"
    ev = to_evidence(runs, pool, list(range(14)), rules, scores=scores, rid="A")[0]
    assert (ev.interval_start, ev.interval_end) == (0.4, 1.6)                # the whole cutting shot, not 1.0–1.4
    short = np.array([.10] * 8 + [.30, .30] + [.27, .27, .27, .10])          # only the 0.4 s shot 1.6–2.0 matches strongly
    scores = Scores(["A"], short[:, None], np.eye(1, dtype=bool), np.eye(1))
    runs = candidate_runs(q, pool, scores, list(range(14)), rules, share_siblings=True)
    ev = to_evidence(runs, pool, list(range(14)), rules, scores=scores, rid="A")[0]
    assert ev.interval_start == 1.6 and ev.interval_end - ev.interval_start >= 0.8   # grows into the matching next shot
    assert ev.interval_end <= 2.8


def test_an_action_filmed_inside_a_required_place_is_not_swallowed_by_the_place():
    """'Milk poured into coffee' filmed in front of 'the wooden interior': the place scores higher
    on raw similarity everywhere, but the pour frames are unusual for the pour and ordinary for
    the place, so recovery may still offer them.  A look-alike that is just as unusual on the
    same frames stays a rival and blocks it."""
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from verification_engine.retrieval import Pool, RetrievalRules, assign, concept_vectors, score
    def req(rid, desc):
        return Requirement(id=rid, type=T.VISUAL, description=desc, target=desc, source_page=1, source_quote="q", verification_method="clip", approved=True)
    place, action = req("P", "wooden interior"), req("A", "milk being poured")
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "take.mov"} for t in range(12)]
    #                 the place is in every shot            | the pour (0.6-1.0 s): unusual for the action
    place_raw = np.array([.31, .32, .31, .30, .30, .30, .32, .33, .31, .32, .31, .32])
    action_raw = np.array([.17, .18, .17, .27, .27, .28, .18, .17, .18, .17, .18, .17])
    class Model:   # orthogonal unit "text vectors": raw scores are just the frame embeddings
        def texts(self, prompts):
            return np.tile([1.0, 0.0], (len(prompts), 1)) if "interior" in prompts[0] else np.tile([0.0, 1.0], (len(prompts), 1))
    pool = Pool(frames, np.stack([place_raw, action_raw], 1), {"take.mov": [0.6, 1.2]})
    rules = RetrievalRules(floor=0.28, low=0.26, anchor=0.29)
    scores = score(pool.embeddings, concept_vectors(Model(), [place, action]), rules, [place, action])
    got = assign([place, action], pool, scores, list(range(12)), rules)
    assert [(r.start, r.end) for r in got["A"]] == [(0.6, 1.0)]
    off = assign([place, action], pool, scores, list(range(12)), RetrievalRules(floor=0.28, low=0.26, anchor=0.29, standout_z=99))
    assert off["A"] == []                                             # without the rule the place swallows the pour
    # a look-alike rival that is just as unusual on those frames keeps blocking them
    twin = req("T", "cream poured over tea")
    twin_raw = action_raw + 0.02
    class Model3(Model):
        def texts(self, prompts):
            if "tea" in prompts[0]:
                return np.tile([0.0, 0.0, 1.0], (len(prompts), 1))
            return np.tile([1.0, 0.0, 0.0], (len(prompts), 1)) if "interior" in prompts[0] else np.tile([0.0, 1.0, 0.0], (len(prompts), 1))
    pool3 = Pool(frames, np.stack([place_raw, action_raw, twin_raw], 1), {"take.mov": [0.6, 1.2]})
    scores3 = score(pool3.embeddings, concept_vectors(Model3(), [place, action, twin]), rules, [place, action, twin])
    assert assign([place, action, twin], pool3, scores3, list(range(12)), rules)["A"] == []


def test_the_same_shot_is_never_suggested_twice():
    import numpy as np
    from schemas import Requirement, RequirementType as T
    from verification_engine.retrieval import Pool, RetrievalRules, Run, Scores, to_evidence
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "take.mov"} for t in range(15)]
    raw = np.array([[.1], [.1], [.1], [.31], [.30], [.1], [.32], [.33], [.1], [.1], [.1], [.30], [.31], [.1], [.1]])
    scores = Scores(["A"], raw, np.eye(1, dtype=bool), np.eye(1))
    pool = Pool(frames, np.zeros((15, 1)), {"take.mov": [0.6, 2.0]})       # shot 0.6-2.0 holds two separate moments
    def run(i, j): return Run("take.mov", frames[i:j], [float(v) for v in raw[i:j, 0]], list(range(i, j)))
    found = [run(6, 8), run(3, 5), run(11, 13)]
    ev = to_evidence(found, pool, list(range(15)), RetrievalRules(floor=0.28, low=0.26), scores=scores, rid="A")
    spans = [(e.interval_start, e.interval_end) for e in ev]
    assert len(spans) == len(set(spans)) == 2                                 # 0.6-2.0 once, then the next distinct shot


def test_double_check_looks_at_possible_moments_of_lookalike_items_and_names_the_other_one():
    """Two look-alikes swap the best score frame by frame, so CLIP forms no moment for either.
    With consent, the vision check is still asked about the frames where each possibly
    appears, and the question names the look-alike so it can answer "that is the other one"."""
    import numpy as np
    from agents.verification_agent import VerificationAgent
    from schemas import Finding, Requirement, RequirementType as T, Status, VerificationResult
    from verification_engine.retrieval import Pool, RetrievalRules, Scores
    def req(rid, desc):
        return Requirement(id=rid, type=T.VISUAL, description=desc, target=desc, source_page=1, source_quote="q", verification_method="clip", approved=True)
    yellow, cream = req("Y", "round pastry with yellow filling"), req("C", "round pastry topped with cream")
    frames = [{"timestamp": round(t * 0.2, 1), "path": f"/tmp/f{t}.jpg", "source_video_path": "reel.mp4"} for t in range(8)]
    y = np.array([.10, .29, .28, .29, .28, .10, .10, .10])
    c = np.array([.10, .28, .29, .28, .29, .10, .10, .10])
    scores = Scores(["Y", "C"], np.stack([y, c], 1), np.eye(2, dtype=bool), np.array([[1, .8], [.8, 1]]))
    pool, rules = Pool(frames, np.zeros((8, 2)), {}), RetrievalRules(floor=0.28, low=0.26)
    agent = VerificationAgent.__new__(VerificationAgent)
    agent._scores, agent._retrieval = (scores, list(range(8))), (pool, [], rules, {})
    results = {}
    for q in (yellow, cream):
        r = VerificationResult(requirement_id=q.id, expected=q.description, method="m", status=Status.NEEDS_REVIEW,
                               finding=Finding.AMBIGUOUS, actual="Possible match, not confirmed", reason="r", recommendation="x")
        r.evidence += agent._possible_moments(q, pool, scores, list(range(8)), rules)
        results[q.id] = r
    assert results["Y"].evidence and results["Y"].evidence[0].interval_start == 0.2
    asked = []
    def validate(text, paths):
        asked.append(text)
        return ("yes", "the yellow filling is visible") if "yellow" in text.split(".")[0] else ("unsure", "can't tell")
    agent._confirm_reel_items([yellow, cream], results, validate, lambda *a: None)
    assert results["Y"].status == Status.PASS and "Confirmed on a closer look" in results["Y"].reason
    assert results["C"].status == Status.NEEDS_REVIEW                      # "unsure" changes nothing
    assert any("different checklist item from: round pastry topped with cream" in t for t in asked)


def test_close_calls_are_decided_on_every_frame_both_ways():
    """5 samples a second can land on either side of the floor.  A close call is re-decided on
    every frame of the moment with the same floor, rivals and minimum duration (0.4 s in a row
    for a visual item): it can become a pass, and a borderline pass can be withdrawn."""
    import numpy as np
    from schemas import Finding, Requirement, RequirementType as T, Status
    from verification_engine.retrieval import Pool, RetrievalRules, Scores, closer_look, reel_result
    q = Requirement(id="S", type=T.VISUAL, description="blue sofa", target="blue sofa", source_page=1, source_quote="q", verification_method="clip", approved=True)
    other = Requirement(id="O", type=T.VISUAL, description="shelves", target="shelves", source_page=1, source_quote="q", verification_method="clip", approved=True)
    frames = [{"timestamp": round(t * 0.2, 1), "path": "", "source_video_path": "reel.mp4"} for t in range(6)]
    rules = RetrievalRules(floor=0.28, low=0.26)
    vectors = {"S": np.array([1.0, 0.0]), "O": np.array([0.0, 1.0])}   # dense "embeddings" are the scores themselves
    class Model:
        def embeddings(self, fs): return np.array([[f["s"], f["o"]] for f in fs])
    def dense(values):   # 30 fps frames over the moment with the given sofa scores
        return lambda clip, a, b: [{"timestamp": a + n / 30, "path": "", "s": v, "o": 0.20} for n, v in enumerate(values)]
    def check(sampled, dense_values):
        raw = np.array([[v, 0.20] for v in sampled])
        scores = Scores(["S", "O"], raw, np.eye(2, dtype=bool), np.eye(2))
        pool = Pool(frames, np.zeros((6, 2)), {})
        first = reel_result(q, pool, scores, list(range(6)), rules, [q, other])
        return first, closer_look(q, first, pool, scores, list(range(6)), rules, Model(), vectors, dense(dense_values))
    # sampled: only one frame reaches the floor -> possible match; every frame: 0.5 s above it -> pass
    first, after = check([.10, .275, .281, .277, .10, .10], [.27] * 6 + [.283] * 15 + [.27] * 6)
    assert first.finding == Finding.AMBIGUOUS and after.status == Status.PASS
    # sampled: two frames just above the floor -> pass; every frame: only 0.2 s above it -> withdrawn
    first, after = check([.10, .281, .282, .10, .10, .10], [.27] * 6 + [.283] * 6 + [.27] * 12)
    assert first.status == Status.PASS and after.status == Status.NEEDS_REVIEW and after.finding == Finding.AMBIGUOUS
    # a clear pass is not re-decided
    first, after = check([.10, .33, .34, .10, .10, .10], [.27] * 30)
    assert first.status == after.status == Status.PASS


def test_recheck_asks_the_double_check_where_the_repair_placed_footage():
    """A clip scaled down into the reel can score below every CLIP floor.  With consent, the
    re-check of a fixed reel also asks the vision check about exactly where Smart Repair put it;
    a pass still needs its clear "yes"."""
    import numpy as np
    from agents.verification_agent import VerificationAgent
    from schemas import Finding, Requirement, RequirementType as T, Status, VerificationResult
    from verification_engine.retrieval import Pool, RetrievalRules, Scores
    q = Requirement(id="P", type=T.ACTIVITY, description="milk being poured", target="milk being poured", source_page=1, source_quote="q", verification_method="clip", approved=True)
    frames = [{"timestamp": round(t * 0.2, 1), "path": f"/tmp/p{t}.jpg", "source_video_path": "fixed.mp4"} for t in range(10)]
    scores = Scores(["P"], np.full((10, 1), 0.2), np.eye(1, dtype=bool), np.eye(1))
    agent = VerificationAgent.__new__(VerificationAgent)
    agent._scores, agent._retrieval = (scores, list(range(10))), (Pool(frames, np.zeros((10, 1)), {}), [], RetrievalRules(), {})
    def result():
        return {"P": VerificationResult(requirement_id="P", expected="x", method="m", status=Status.NEEDS_REVIEW,
                                        finding=Finding.NOT_DETECTED, actual="Not detected", reason="r", recommendation="x")}
    asked = []
    def yes(text, paths):
        asked.append(paths); return "yes", "milk is poured into the glass"
    plain = result(); agent._look_at = {}
    agent._confirm_reel_items([q], plain, yes, lambda *a: None)
    assert plain["P"].status == Status.NEEDS_REVIEW and not asked          # nothing to look at: unchanged
    fixed = result(); agent._look_at = {"P": [(0.8, 1.4)]}
    agent._confirm_reel_items([q], fixed, yes, lambda *a: None)
    assert fixed["P"].status == Status.PASS and asked[-1] == ["/tmp/p4.jpg", "/tmp/p6.jpg", "/tmp/p7.jpg"]
    unsure = result()
    agent._confirm_reel_items([q], unsure, lambda t, p: ("unsure", "?"), lambda *a: None)
    assert unsure["P"].status == Status.NEEDS_REVIEW                       # no "yes", no pass


def test_the_double_check_never_confirms_an_opening_requirement_outside_its_window():
    import numpy as np
    from agents.verification_agent import VerificationAgent
    from schemas import Finding, Requirement, RequirementType as T, Status, VerificationResult
    from verification_engine.retrieval import Pool, RetrievalRules, Scores
    q = Requirement(id="O", type=T.OPENING, description="the cafe", target="the cafe", source_page=1, source_quote="q",
                    verification_method="clip", approved=True, parameters={"window_seconds": 3})
    frames = [{"timestamp": round(t * 0.2, 1), "path": f"/tmp/o{t}.jpg", "source_video_path": "reel.mp4"} for t in range(40)]
    raw = np.full((40, 1), 0.2); raw[25:30] = 0.27                      # only at 5.0-5.8 s, after the opening window
    scores = Scores(["O"], raw, np.eye(1, dtype=bool), np.eye(1))
    agent = VerificationAgent.__new__(VerificationAgent)
    pool, rules = Pool(frames, np.zeros((40, 1)), {}), RetrievalRules()
    agent._scores, agent._retrieval, agent._look_at = (scores, list(range(40))), (pool, [], rules, {}), {}
    r = VerificationResult(requirement_id="O", expected="x", method="m", status=Status.NEEDS_REVIEW, finding=Finding.AMBIGUOUS,
                           actual="Possible match, not confirmed", reason="r", recommendation="x")
    r.evidence += agent._possible_moments(q, pool, scores, list(range(40)), rules)
    assert r.evidence == []                                            # nothing possible inside the window
    asked = []
    agent._confirm_reel_items([q], {"O": r}, lambda t, p: (asked.append(p), ("yes", "a cafe"))[1], lambda *a: None)
    assert r.status == Status.NEEDS_REVIEW and not asked
