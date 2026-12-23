"""Regression: a "Possible match" the AI did not confirm (the Bakery B cream pastry, which IS in the reel).

The creator must be able to watch the moment, say "Yes, it's there" or "No, find recovery footage",
and a "yes" must hold in the fixed-reel re-check and the final result.  Runs the real app on the
creator's real Bakery B footage (data/bakery-collab, gitignored); skipped where that footage or the
CLIP weights are not available.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAMPAIGN = ROOT / "data" / "bakery-collab"

DRIVER = textwrap.dedent('''
    import json, os, sys
    sys.path.insert(0, os.getcwd())
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from schemas import Requirement
    folder = Path(sys.argv[1]); mode = sys.argv[2]
    reqs = [Requirement(**{**r, "approved": True}) for r in json.loads((folder / "eval/requirements.json").read_text())["requirements"]]
    cream = next(q.id for q in reqs if "cream" in q.description.lower())
    pour = next(q.id for q in reqs if "poured" in q.description.lower())
    at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=175)
    at.session_state["revision_path"] = folder / "Bakery_Test_Revision.mp4"
    at.session_state["source_paths"] = sorted((folder / "raw-clips").glob("*.mov"))
    at.session_state["requirements"] = reqs
    at.run()
    next(b for b in at.button if b.label == "Check my reel").click().run()
    assert not at.exception, at.exception
    r = next(x for x in at.session_state["results"] if x.requirement_id == cream)
    print("CREAM_AFTER_CHECK:", r.status.value, r.finding.value)
    print("CREAM_OPTIONS:", any(b.key == f"yes_{cream}" for b in at.button), any(b.key == f"no_{cream}" for b in at.button),
          any("Watch the moment" in e.label for e in at.expander))
    if mode == "no":
        next(b for b in at.button if b.key == f"no_{cream}").click().run()
        r = next(x for x in at.session_state["results"] if x.requirement_id == cream)
        print("AFTER_NO:", r.finding.value, at.session_state["step"], any(c.key and c.key.startswith(f"confirm_{cream}") for c in at.checkbox)
              or any(t.key == f"add_{cream}" for t in at.toggle))
        sys.exit(0)
    # the creator confirms everything that really is in the reel, item by item (the cream pastry included)
    present = {k for k, v in json.loads((folder / "truth_by_id.json").read_text()).items() if v["in_reel"]}
    while True:
        nxt = [b for b in at.button if b.key and b.key.startswith("yes_") and not b.key.startswith("yes_fixed_") and b.key[4:] in present]
        if not nxt:
            break
        nxt[0].click().run()
    r = next(x for x in at.session_state["results"] if x.requirement_id == cream)
    print("CREAM_AFTER_YES:", r.status.value, r.reason)
    at.session_state["nav_to"] = "④ Fix & export"; at.run()
    for cb in at.checkbox:
        if cb.key and cb.key.startswith(f"confirm_{pour}"):
            cb.check()
    at.run()
    print("FIXABLE_HAS_CREAM:", any((c.key or "").startswith(f"confirm_{cream}") for c in at.checkbox) or any(t.key == f"add_{cream}" for t in at.toggle))
    next(b for b in at.button if b.label == "Create my fixed reel").click().run()
    assert not at.exception, at.exception
    again = {x.requirement_id: x for x in at.session_state["repair_results"]}
    print("RECHECK_CREAM:", again[cream].status.value, again[cream].reason)
    print("RECHECK_POUR:", again[pour].status.value, again[pour].actual)
    summary = [m.value for m in at.markdown if 'class="summary' in m.value]
    print("FINAL:", "Ready to post" in (summary[-1] if summary else ""), sum(x.status.value == "PASS" for x in again.values()), len(again))
''')


def _ready() -> bool:
    if not (CAMPAIGN / "eval" / "requirements.json").exists() or not (CAMPAIGN / "truth_by_id.json").exists():
        return False
    cache = Path(os.getenv("CUTGUARD_MODEL_CACHE", ROOT / "cache")) / "huggingface" / "models--openai--clip-vit-base-patch32"
    return cache.exists()


def _drive(tmp_path, mode):
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "0", "CUTGUARD_STORE_BACKEND": "local", "CUTGUARD_OBJECT_STORE": "local",
           "SUPABASE_URL": "", "SUPABASE_ANON_KEY": "", "OPENAI_API_KEY": "",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs"),
           "CUTGUARD_LOCK_DIR": str(tmp_path / "locks")}
    script = tmp_path / "drive.py"; script.write_text(DRIVER)
    done = subprocess.run([sys.executable, str(script), str(CAMPAIGN), mode], cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    return done.stdout + done.stderr[-3000:]


@pytest.mark.skipif(not _ready(), reason="needs the creator's Bakery B footage (data/bakery-collab) and the CLIP weights")
def test_cream_pastry_yes_holds_through_the_fixed_reel(tmp_path):
    out = _drive(tmp_path, "yes")
    assert "CREAM_AFTER_CHECK: NEEDS_REVIEW ambiguous" in out, out
    assert "CREAM_OPTIONS: True True True" in out, out                       # preview + yes + no
    assert "CREAM_AFTER_YES: PASS Confirmed by you after watching it." in out, out
    assert "FIXABLE_HAS_CREAM: False" in out, out                             # confirmed: not offered for repair
    assert "RECHECK_CREAM: PASS Confirmed by you in your reel" in out, out    # the decision holds in the fixed reel
    assert "RECHECK_POUR: PASS Added at" in out, out
    assert "FINAL: True 7 7" in out, out


@pytest.mark.skipif(not _ready(), reason="needs the creator's Bakery B footage (data/bakery-collab) and the CLIP weights")
def test_cream_pastry_no_sends_it_to_recovery(tmp_path):
    out = _drive(tmp_path, "no")
    assert "CREAM_OPTIONS: True True True" in out, out
    assert "AFTER_NO: not_detected ④ Fix & export True" in out, out           # missing now, with its clip offered
