"""Consent-gated reasoning over already-selected local candidate frames."""
from __future__ import annotations
import base64, os
from pathlib import Path
from dotenv import load_dotenv
from config import ROOT

def reason(requirement: str, frames: list[str]) -> str:
    load_dotenv(ROOT / '.env')
    from openai import OpenAI
    content=[{"type":"input_text","text":f"Requirement: {requirement}. Compare these selected source/revision candidate frames. State whether the specific required action/scene is visibly present; if uncertain say UNCERTAIN. Do not infer from semantic similarity alone."}]
    for path in frames:
        content.append({"type":"input_image","image_url":"data:image/jpeg;base64,"+base64.b64encode(Path(path).read_bytes()).decode()})
    response=OpenAI().responses.create(model=os.getenv('OPENAI_VISION_MODEL','gpt-4o-mini'),input=[{"role":"user","content":content}])
    return response.output_text


def validate_sequence(requirement: str, frames: list[str]) -> tuple[str, str]:
    """Ask the vision model whether a short sequence shows the requirement.

    Returns ("yes" | "no" | "unsure", one-sentence reason).  Sends only the given
    still frames.  Callers must check the creator's consent before calling.
    """
    load_dotenv(ROOT / '.env')
    from openai import OpenAI
    from pydantic import BaseModel, ConfigDict

    class Verdict(BaseModel):
        model_config = ConfigDict(extra="forbid")
        verdict: str
        reason: str

    content = [{"type": "input_text", "text": (
        f"Requirement: {requirement}\n"
        "These stills are in time order from one short clip. Does this clip clearly show the requirement itself "
        "(the specific action, object or text), not just something related or similar? "
        "Answer verdict = yes, no or unsure, and a one-sentence reason.")}]
    for path in frames[:4]:
        content.append({"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode()})
    response = OpenAI().responses.parse(model=os.getenv('OPENAI_VISION_MODEL', 'gpt-4o-mini'),
                                        input=[{"role": "user", "content": content}], text_format=Verdict)
    parsed = response.output_parsed
    verdict = (parsed.verdict or "").strip().lower() if parsed else "unsure"
    return (verdict if verdict in ("yes", "no", "unsure") else "unsure"), (parsed.reason if parsed else "")
