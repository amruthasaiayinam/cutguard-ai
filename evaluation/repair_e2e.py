"""Drive the real CutGuard app (Streamlit AppTest) end to end on real footage.

check -> confirm possible matches (as a creator would after watching) -> render -> re-check.
Writes a summary to <outputs>/repair_e2e.json.  Requirements come from the
hand-labelled evaluation file plus the guide's own technical rules.
"""
import json, os, sys, time
sys.path.insert(0, os.getcwd())
from pathlib import Path
import fitz
from streamlit.testing.v1 import AppTest
from document_engine.requirement_parser import parse_requirements
from evaluation.recovery_eval import GT, requirements
from schemas import EvidenceRole, RequirementType as T

guide = Path(sys.argv[1]); libraries = sys.argv[2].split(","); step = sys.argv[3] if len(sys.argv) > 3 else "all"
import pickle
state_file = Path(os.environ["CUTGUARD_OUTPUT_DIR"], "e2e_state.pkl")
clips = [Path(os.path.expanduser(f)) for lib in libraries for f in GT["libraries"][lib]]
doc = fitz.open(guide)
technical = [r for r in parse_requirements([{"page": i + 1, "text": p.get_text()} for i, p in enumerate(doc)])
             if r.type in (T.DURATION, T.ASPECT, T.FORMAT)]
reqs = requirements()
for n, r in enumerate(technical, len(reqs) + 1):
    reqs.append(r.model_copy(update={"id": f"R{n:03d}", "approved": True}))
t0 = time.time()
at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=170)
at.session_state["guide_path"] = guide
at.session_state["revision_path"] = Path(GT["reel"])
at.session_state["source_paths"] = clips
at.session_state["requirements"] = reqs
at.run()
if step in ("all", "check"):
    next(b for b in at.button if b.label == "Check my reel").click().run()
    assert not at.exception, at.exception
    print(f"check {time.time() - t0:.0f}s, errors={[e.value for e in at.error]}")
    state_file.write_bytes(pickle.dumps(at.session_state["results"]))
else:
    at.session_state["results"] = pickle.loads(state_file.read_bytes())
    at.session_state["nav_to"] = "③ Results"
    at.run()
if step in ("all", "fix"):
    next(b for b in at.button if b.label == "Fix what's missing →").click().run()   # the creator's next action
title = {r.id: r.description for r in reqs}
for r in at.session_state["results"]:
    c = [e for e in r.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE]
    print(f"  {title[r.requirement_id][:38]:38s} {r.status.value:12s} {r.finding.value:12s}",
          [f"{Path(e.source_video_path).name} {e.interval_start:.1f}-{e.interval_end:.1f} {'checked' if e.validated else 'possible'}" for e in c])
if step == "check":
    sys.exit(0)
# Creator watches each possible match and confirms it.
confirm = [cb for cb in at.checkbox if cb.key and cb.key.startswith("confirm_")]
for cb in confirm:
    cb.check()
at.run()
for cb in at.checkbox:
    if cb.key == "length_ok":
        cb.check()
at.run()
print("before you create it:")
for m in at.markdown:
    if '<div class="line">' in m.value and any(w in m.value for w in ("music", "sound", "silent", "limit", "minimum")):
        print("  ", m.value.split("</div>")[0].split('">')[-1].replace("&nbsp;", " "))
t1 = time.time()
next(b for b in at.button if b.label == "Create my fixed reel").click().run()
assert not at.exception, at.exception
print(f"fix + re-check {time.time() - t1:.0f}s, errors={[e.value for e in at.error]}")
out = at.session_state["repair_path"]
again = at.session_state["repair_results"]
summary = [m.value for m in at.markdown if 'class="summary' in m.value]
print("final:", summary[-1] if summary else None)
for r in again:
    print(f"  {title[r.requirement_id][:38]:38s} {r.status.value:12s} {r.actual}")
Path(os.environ["CUTGUARD_OUTPUT_DIR"], "repair_e2e.json").write_text(json.dumps({
    "fixed": out, "facts": at.session_state["repair_facts"],
    "results": [{"req": title[r.requirement_id], "status": r.status.value, "actual": r.actual} for r in again]}, indent=1))
