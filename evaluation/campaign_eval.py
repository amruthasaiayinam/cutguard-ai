"""Run the real CutGuard app on a new campaign folder, exactly as a creator would.

    python evaluation/campaign_eval.py parse data/<campaign>     # read the guide (OpenAI if reachable, else local fallback)
    python evaluation/campaign_eval.py check data/<campaign>     # check the reel (Streamlit AppTest of app.py)
    python evaluation/campaign_eval.py fix   data/<campaign>     # confirm suggestions, create the fixed reel, re-check
    add --vision to check/fix to switch on the consent-gated AI double-check (sends a few stills to OpenAI)
    results go to eval/ (or eval/vision/ with --vision)

A campaign folder holds one guide PDF, one finished reel and raw-clips/.  Nothing
here is campaign-specific: the checklist comes from the guide, the creator
presses "Select all", watches each suggested clip and confirms it.
Results go to <campaign>/eval/ (that folder is gitignored with data/).
"""
import json, os, pickle, sys, time
sys.path.insert(0, os.getcwd())
from pathlib import Path

step, folder = sys.argv[1], Path(sys.argv[2])
vision = "--vision" in sys.argv
out = folder / "eval"; out.mkdir(exist_ok=True)
base = out
if vision:
    out = out / "vision"; out.mkdir(exist_ok=True)
guide = next(folder.glob("*.pdf"))
reel = next(p for p in folder.iterdir() if p.suffix.lower() in (".mp4", ".mov"))
clips = sorted(p for p in (folder / "raw-clips").iterdir() if p.suffix.lower() in (".mp4", ".mov"))

if step == "parse":
    from document_engine.pdf_extractor import extract_pdf
    from agents.requirements_agent import RequirementsAgent
    t0 = time.time()
    reqs, events = RequirementsAgent().run_pages(extract_pdf(guide))
    mode = next((e.message for e in events if e.message.startswith("Used ")), "?")
    (out / "requirements.json").write_text(json.dumps({"mode": mode, "seconds": round(time.time() - t0, 1),
        "requirements": [r.model_dump(mode="json") for r in reqs]}, indent=1))
    print(mode)
    for r in reqs:
        print(f"  {r.id} {r.type.value:16s} {r.description}  ->  target: {r.target}  {r.parameters or ''}")
    sys.exit(0)

from streamlit.testing.v1 import AppTest
from schemas import EvidenceRole, Requirement
saved = json.loads((base / "requirements.json").read_text())
reqs = [Requirement(**{**r, "approved": True}) for r in saved["requirements"]]   # the creator presses "Select all"
title = {r.id: r.description for r in reqs}
at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=175)
at.session_state["guide_path"] = guide
at.session_state["revision_path"] = reel
at.session_state["source_paths"] = clips
at.session_state["requirements"] = reqs
at.session_state["external_vision_consent"] = vision
at.run()
state = out / "check_state.pkl"
if step == "check":
    t0 = time.time()
    next(b for b in at.button if b.label == "Check my reel").click().run()
    assert not at.exception, at.exception
    state.write_bytes(pickle.dumps(at.session_state["results"]))
    rows = []
    for r in at.session_state["results"]:
        cands = [{"clip": Path(e.source_video_path).name, "start": round(e.interval_start, 2), "end": round(e.interval_end, 2),
                  "validated": bool(e.validated)} for e in r.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE]
        rows.append({"item": title[r.requirement_id], "status": r.status.value, "finding": r.finding.value,
                     "actual": r.actual, "recovery": cands})
        print(f"  {title[r.requirement_id][:46]:46s} {r.status.value:12s} {r.finding.value:12s} {str(r.actual)[:60]}")
        for c in cands:
            print(f"      suggest {c['clip']} {c['start']:.2f}-{c['end']:.2f} {'checked' if c['validated'] else 'possible'}")
    (out / "check.json").write_text(json.dumps({"seconds": round(time.time() - t0), "results": rows}, indent=1))
    print(f"check {time.time() - t0:.0f}s, errors={[e.value for e in at.error]}")
    sys.exit(0)

# fix: open results, follow the app's own next action, confirm each suggestion as a creator would after watching it
at.session_state["results"] = pickle.loads(state.read_bytes())
at.session_state["nav_to"] = "③ Results"
at.run()
truth_file = folder / "truth_by_id.json"
truth = json.loads(truth_file.read_text()) if truth_file.exists() else {}
present = {rid for rid, t in truth.items() if t["in_reel"]}
# The creator watches each "likely" moment and confirms the ones that really are in the reel.
def press_all(prefix, wanted):
    """Press every confirm button with this prefix whose item is wanted (re-reading the page after each click)."""
    done = set()
    while True:
        nxt = [b for b in at.button if b.key and b.key.startswith(prefix) and b.key[len(prefix):] not in done
               and (prefix != "yes_" or not b.key.startswith("yes_fixed_")) and (wanted is None or b.key[len(prefix):] in wanted)]
        if not nxt:
            return
        done.add(nxt[0].key[len(prefix):]); nxt[0].click(); at.run()
press_all("yes_", present if truth else None)
print("confirmed by the creator:", [r.requirement_id for r in at.session_state["results"] if r.reason == "Confirmed by you after watching it."])
fix = [b for b in at.button if b.label == "Fix what's missing →"]
if not fix:
    print("No 'Fix what's missing' action offered."); sys.exit(0)
fix[0].click().run()
# The creator watches each possible match and confirms it for the items they know are missing from
# their reel (from truth_by_id.json if labelled; otherwise every suggestion is confirmed).
missing = {rid for rid, t in truth.items() if not t["in_reel"]} if truth else None
for cb in [cb for cb in at.checkbox if cb.key and cb.key.startswith("confirm_")]:
    if missing is None or cb.key.split("_")[1] in missing:
        cb.check()
for tg in [t for t in at.toggle if t.key and t.key.startswith("add_")]:
    if missing is not None and tg.key.split("_", 1)[1] not in missing:
        tg.set_value(False)            # a checked clip for an item already in the reel: the creator leaves it out
at.run()
for cb in at.checkbox:
    if cb.key == "length_ok":
        cb.check()
at.run()
notes = []
for m in at.markdown:
    if '<div class="line">' in m.value:
        notes.append(m.value.split("</div>")[0].split('">')[-1].replace("&nbsp;", " "))
print("before you create it:"); [print("  ", n) for n in notes]
create = [b for b in at.button if b.label == "Create my fixed reel"]
if not create:
    print("No 'Create my fixed reel' button:", [b.label for b in at.button], [e.value for e in at.error], [w.value for w in at.warning])
    (out / "fix.json").write_text(json.dumps({"created": False, "notes": notes, "buttons": [b.label for b in at.button],
        "warnings": [w.value for w in at.warning], "errors": [e.value for e in at.error]}, indent=1)); sys.exit(0)
t1 = time.time()
create[0].click().run()
assert not at.exception, at.exception
# In the final check the creator watches the fixed reel and confirms what is now in it (present before, or added).
press_all("yes_fixed_", set(truth) if truth else None)
again = at.session_state["repair_results"]
summary = [m.value for m in at.markdown if 'class="summary' in m.value]
print(f"fix + re-check {time.time() - t1:.0f}s, errors={[e.value for e in at.error]}")
print("final:", summary[-1] if summary else None)
for r in again:
    print(f"  {title[r.requirement_id][:46]:46s} {r.status.value:12s} {r.actual}")
(out / "fix.json").write_text(json.dumps({"created": True, "seconds": round(time.time() - t1), "fixed": str(at.session_state["repair_path"]),
    "facts": at.session_state["repair_facts"], "notes": notes,
    "results": [{"item": title[r.requirement_id], "status": r.status.value, "actual": r.actual} for r in again]}, indent=1, default=str))
