"""Run CutGuard on local files from the terminal and print every result.

    python scripts/check_campaign.py --guide guide.pdf --reel final.mov [--raw clip1.mov clip2.mov ...]

Requirements are extracted from the guide (OpenAI if OPENAI_API_KEY is set,
otherwise the local parser) and all are auto-approved, so treat the output as
a developer check, not as the creator approval workflow.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.coordinator import CutGuardCoordinator  # noqa: E402
from document_engine.pdf_extractor import extract_pdf  # noqa: E402
from schemas import EvidenceRole  # noqa: E402
from video_engine.ocr import read_frames  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--guide", required=True)
    parser.add_argument("--reel", required=True)
    parser.add_argument("--raw", nargs="*", default=[])
    args = parser.parse_args()
    coordinator = CutGuardCoordinator()
    requirements = coordinator.parse_pages(extract_pdf(args.guide))
    for requirement in requirements:
        requirement.approved = True
    started = time.time()
    run = coordinator.analyze(args.raw, args.reel, requirements, read_frames,
                              lambda agent, state, value, detail: print(f"  [{value:4.0%}] {agent}: {detail}"))
    print(f"\nFinished in {time.time() - started:.1f}s. Excluded raw clips: {run.excluded_sources or 'none'}\n")
    for r in run.results:
        print(f"{r.requirement_id} {r.status.value:<12} {(r.finding.value if r.finding else ''):<13} {r.expected[:70]}")
        print(f"    observed: {r.actual}")
        print(f"    reason:   {r.reason[:300]}")
        for e in r.evidence:
            where = "reel" if e.role == EvidenceRole.REEL else Path(e.source_video_path or "").name
            span = f" suggested {e.interval_start:.1f}-{e.interval_end:.1f}s" if e.interval_start is not None else ""
            print(f"    evidence: {where} @ {e.timestamp:.2f}s score={e.score}{span}")


if __name__ == "__main__":
    main()
