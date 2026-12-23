"""Runs the real Streamlit script headlessly (streamlit.testing.AppTest)."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import make_clip

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, os.getcwd())
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from schemas import Requirement, RequirementType as T

    reel, guide = sys.argv[1], sys.argv[2]
    def req(rid, rtype, target=None, **p):
        return Requirement(id=rid, type=rtype, description=target or rtype.value, target=target, source_page=1,
                           source_quote="q", verification_method="t", parameters=p, approved=True)
    at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=120)
    at.session_state["guide_path"] = Path(guide)
    at.session_state["revision_path"] = Path(reel)
    at.session_state["requirements"] = [req("R1", T.DURATION, min_seconds=1, max_seconds=10),
                                        req("R2", T.ASPECT, aspect="9:16"), req("R3", T.VISUAL, "red product")]
    at.run()
    assert not at.exception, at.exception
    next(b for b in at.button if b.label == "Check my reel").click().run()
    errors = [e.value for e in at.error]
    results = at.session_state["results"] if "results" in at.session_state else None
    print("ERRORS:", errors)
    print("RESULTS:", [(r.requirement_id, r.status.value) for r in results] if results else None)
''')


def run_app(project: Path, tmp_path: Path) -> str:
    reel = make_clip(tmp_path / "reel.mp4", [("red", 2)])
    guide = tmp_path / "guide.pdf"
    import fitz
    doc = fitz.open(); doc.new_page().insert_text((72, 72), "Duration 1-10 seconds."); doc.save(guide)
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "0", "CUTGUARD_STORE_BACKEND": "local", "CUTGUARD_OBJECT_STORE": "local",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_CACHE_DIR": str(tmp_path / "cache"),
           "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs"), "OPENAI_API_KEY": ""}
    script = tmp_path / "drive_app.py"
    script.write_text(SCRIPT)
    done = subprocess.run([sys.executable, str(script), str(reel), str(guide)], cwd=project, env=env, capture_output=True, text=True, timeout=300)
    return done.stdout + done.stderr


@pytest.mark.skipif(pytest.importorskip("streamlit") is None, reason="streamlit not installed")
def test_run_verification_without_raw_clips_in_the_real_app(tmp_path):
    output = run_app(ROOT, tmp_path)
    assert "ERRORS: []" in output, output
    assert "('R1', 'PASS')" in output and "('R2', 'PASS')" in output, output
    # Without local CLIP weights the visual check degrades to review, never a crash.
    assert "('R3'," in output, output


GUARD_SCRIPT = textwrap.dedent('''
    import os, sys, threading, time
    sys.path.insert(0, os.getcwd())
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from schemas import Requirement, RequirementType as T
    from product.guard import heavy_job_guard

    reel = sys.argv[1]
    held, release = threading.Event(), threading.Event()
    def other_creator():                      # another creator's job holds the machine for ~3 s
        with heavy_job_guard().run("creator:other"):
            held.set(); release.wait(3)
    threading.Thread(target=other_creator, daemon=True).start(); held.wait(5)
    at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=120)
    at.session_state["revision_path"] = Path(reel)
    at.session_state["requirements"] = [Requirement(id="R1", type=T.DURATION, description="d", source_page=1, source_quote="q",
                                                    verification_method="t", parameters={"min_seconds": 1, "max_seconds": 10}, approved=True)]
    at.run()
    t0 = time.time()
    next(b for b in at.button if b.label == "Check my reel").click().run()
    print("WAITED:", round(time.time() - t0, 1))
    print("RESULTS:", [(r.requirement_id, r.status.value) for r in at.session_state["results"]] if "results" in at.session_state else None)
    print("ERRORS:", [e.value for e in at.error], "EXC:", len(at.exception))
''')


def test_a_check_waits_for_another_creators_job_then_finishes(tmp_path):
    reel = make_clip(tmp_path / "reel.mp4", [("red", 2)])
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "0", "CUTGUARD_STORE_BACKEND": "local", "CUTGUARD_OBJECT_STORE": "local",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_CACHE_DIR": str(tmp_path / "cache"),
           "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs"), "CUTGUARD_LOCK_DIR": str(tmp_path / "locks"), "OPENAI_API_KEY": ""}
    script = tmp_path / "guard_app.py"
    script.write_text(GUARD_SCRIPT)
    out = subprocess.run([sys.executable, str(script), str(reel)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    output = out.stdout + out.stderr
    assert "RESULTS: [('R1', 'PASS')]" in output, output     # it ran after the other job, not instead of it
    waited = float(output.split("WAITED:")[1].split()[0])
    assert waited >= 2.5, output                               # it really waited its turn
    assert "ERRORS: [] EXC: 0" in output, output


LIKELY_SCRIPT = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, os.getcwd())
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from schemas import (EvidenceRole, Finding, FrameEvidence, Requirement, RequirementType as T, Status, VerificationResult)
    def req(rid, rtype, target=None, **p):
        return Requirement(id=rid, type=rtype, description=target or rtype.value, target=target, source_page=1,
                           source_quote="q", verification_method="t", parameters=p, approved=True)
    reqs = [req("R1", T.ASPECT, aspect="9:16"), req("R2", T.VISUAL, "blue sofa")]
    results = [VerificationResult(requirement_id="R1", expected="9:16", method="m", status=Status.PASS, finding=Finding.SATISFIED,
                                  actual="ok", reason="r", recommendation="-"),
               VerificationResult(requirement_id="R2", expected="blue sofa", method="m", status=Status.NEEDS_REVIEW, finding=Finding.LIKELY,
                                  actual="Likely in your reel at 1.4-1.8s", reason="r", recommendation="confirm",
                                  evidence=[FrameEvidence(timestamp=1.4, role=EvidenceRole.REEL, interval_start=1.4, interval_end=1.8)])]
    at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=60)
    at.session_state["revision_path"] = Path(sys.argv[1])
    at.session_state["requirements"] = reqs
    at.session_state["results"] = results
    at.session_state["nav_to"] = "③ Results"
    at.run()
    assert not at.exception, at.exception
    page = " ".join(m.value for m in at.markdown)
    print("LIKELY_LINE:", "Likely in your reel at 0:01" in page, "Check these yourself" in page)
    print("FIX_BUTTON:", any(b.label == "Fix what's missing →" for b in at.button))
    next(b for b in at.button if b.label == "Yes, it's there").click().run()
    assert not at.exception, at.exception
    page = " ".join(m.value for m in at.markdown)
    r2 = at.session_state["results"][1]
    print("CONFIRMED:", r2.status.value, r2.finding.value, "Ready to post" in page)
''')


def test_a_likely_item_is_confirmed_by_the_creator_with_one_click(tmp_path):
    reel = make_clip(tmp_path / "reel.mp4", [("blue", 2)])
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "0", "CUTGUARD_STORE_BACKEND": "local", "CUTGUARD_OBJECT_STORE": "local",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_CACHE_DIR": str(tmp_path / "cache"),
           "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs"), "OPENAI_API_KEY": ""}
    script = tmp_path / "likely.py"; script.write_text(LIKELY_SCRIPT)
    out = subprocess.run([sys.executable, str(script), str(reel)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    text = out.stdout + out.stderr
    assert "LIKELY_LINE: True True" in text, text[-2000:]
    assert "FIX_BUTTON: False" in text, text[-2000:]            # a likely item is not "missing"
    assert "CONFIRMED: PASS satisfied True" in text, text[-2000:]
