"""Does a checklist ever pass on a reel that does not show it?  Product-level, every checklist x every reel.

    python evaluation/negative_eval.py [--vision] [checklist ...]

Checklists: the cafe guide (as parsed, evaluation/cafe_ground_truth.json) and every data/<campaign>/
with eval/requirements.json + truth_by_id.json.  Reels: each campaign's finished reel, plus the unseen
reel in data/unseen_truth.json (labelled before the negative-description work).  Truth: an item is present
only on its own campaign's reel where labelled so (and on the unseen reel where listed).

Each visual item ends as CONFIRMED (pass), LIKELY (CLIP-only, the creator confirms) or not found.
The full product check runs on the reel alone (no raw clips, OCR off: text items are not graded here).
With --vision the consent-gated vision check is on (stills go to OpenAI): calls and stills are counted.
Writes data/negative_eval[_vision].json.
"""
import json, os, sys, time
sys.path.insert(0, os.getcwd())
from pathlib import Path
from schemas import Finding, Requirement, RequirementType, Status

vision = "--vision" in sys.argv
only = [a for a in sys.argv[1:] if not a.startswith("--")]
SEMANTIC = (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING)

from evaluation.recovery_eval import GT, requirements as cafe_requirements
checklists = {"cafe": cafe_requirements("parsed")}
truth = {("cafe", "cafe"): {r["id"] for r in GT["requirements"] if r["in_reel"]}}
reels = {"cafe": GT["reel"]}
for d in sorted(Path("data").iterdir()):
    if (d / "eval" / "requirements.json").exists() and (d / "truth_by_id.json").exists():
        checklists[d.name] = [Requirement(**{**r, "approved": True}) for r in json.loads((d / "eval" / "requirements.json").read_text())["requirements"]]
        reels[d.name] = str(next(p for p in d.iterdir() if p.suffix.lower() in (".mp4", ".mov")))
        truth[(d.name, d.name)] = {k for k, v in json.loads((d / "truth_by_id.json").read_text()).items() if v["in_reel"]}
unseen = json.loads(Path("data/unseen_truth.json").read_text())
reels["unseen"] = unseen["reel"]
for c in checklists:
    truth[(c, "unseen")] = set(unseen.get(c, {}))

calls = {"n": 0, "stills": 0}
if vision:
    import video_engine.vision_reasoner as V
    real = V.validate_sequence
    def counted(text, paths):
        calls["n"] += 1; calls["stills"] += len(paths)
        return real(text, paths)
    V.validate_sequence = counted
from agents.coordinator import CutGuardCoordinator

out_path = Path(f"data/negative_eval{'_vision' if vision else ''}.json")
rows = json.loads(out_path.read_text()) if out_path.exists() else []
rows = [r for r in rows if only and r["checklist"] not in only]
for c, reqs in checklists.items():
    if only and c not in only:
        continue
    for reel_name, reel in reels.items():
        t0 = time.time(); before = dict(calls)
        run = CutGuardCoordinator().analyze([], reel, reqs, lambda frames: [], allow_external_vision=vision)
        present = truth.get((c, reel_name), set())
        for r in run.results:
            q = next(x for x in reqs if x.id == r.requirement_id)
            if q.type not in SEMANTIC:
                continue
            outcome = "CONFIRMED" if r.status == Status.PASS else ("LIKELY" if r.finding == Finding.LIKELY else "not found")
            rows.append({"checklist": c, "reel": reel_name, "item": q.description, "id": q.id, "present": q.id in present,
                         "outcome": outcome, "actual": r.actual})
        rows.append({"checklist": c, "reel": reel_name, "_seconds": round(time.time() - t0, 1),
                     "_vision_calls": calls["n"] - before["n"], "_stills": calls["stills"] - before["stills"]})
        print(f"{c:14s} on {reel_name:14s} {time.time() - t0:5.1f}s", flush=True)
        out_path.write_text(json.dumps(rows, indent=1))

items = [r for r in rows if "item" in r]
def count(pred): return sum(1 for r in items if pred(r))
summary = {
    "present items": count(lambda r: r["present"]),
    "present -> CONFIRMED": count(lambda r: r["present"] and r["outcome"] == "CONFIRMED"),
    "present -> LIKELY": count(lambda r: r["present"] and r["outcome"] == "LIKELY"),
    "present -> not found": count(lambda r: r["present"] and r["outcome"] == "not found"),
    "absent items": count(lambda r: not r["present"]),
    "absent -> CONFIRMED (false pass)": count(lambda r: not r["present"] and r["outcome"] == "CONFIRMED"),
    "absent -> LIKELY (asks the creator)": count(lambda r: not r["present"] and r["outcome"] == "LIKELY"),
    "absent -> not found": count(lambda r: not r["present"] and r["outcome"] == "not found"),
    "vision calls": sum(r.get("_vision_calls", 0) for r in rows), "stills sent": sum(r.get("_stills", 0) for r in rows),
    "seconds": round(sum(r.get("_seconds", 0) for r in rows), 1),
}
print(json.dumps(summary, indent=1))
for r in items:
    if (not r["present"] and r["outcome"] != "not found") or (r["present"] and r["outcome"] == "not found"):
        print(f"  {'ABSENT' if not r['present'] else 'PRESENT'} {r['checklist']}/{r['reel']} {r['item'][:44]} -> {r['outcome']}  ({r['actual'][:50]})")
