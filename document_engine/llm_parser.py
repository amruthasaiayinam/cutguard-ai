"""Optional structured extraction. PDF text only is sent externally, never frames."""
from __future__ import annotations

import os
import re

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict

from config import ROOT
from document_engine.technical import classify_technical, opening_window
from schemas import Requirement, RequirementType

SYSTEM_PROMPT = (
    "You convert a brand's creator guideline into a checklist of verifiable requirements. "
    "Return {requirements:[...]}. type MUST be one of: visual_presence, preparation_activity, text_presence, "
    "opening_content, duration, aspect_ratio, file_format, subjective, unsupported. "
    "Extract every REQUIRED / MUST / SHOULD instruction and every delivery specification. "
    "Split compound instructions into separate items when each part can be checked on its own "
    "(for example 'show the product being opened and then poured' becomes two activities). "
    "Do not split a single quoted campaign line. "
    "For visual items, target is a short concrete visual phrase (subject + action + setting) suitable for image search. "
    "For text items, target is the exact required on-screen text. "
    "Exclude headings, marketing prose, duplicates and sentence fragments. "
    "Every item needs the exact source page and an exact quote from that page. Never invent requirements."
)


class LLMRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str
    description: str
    target: str | None = None
    mandatory: bool = True
    source_page: int
    source_quote: str
    verification_method: str


class RequirementSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirements: list[LLMRequirement]


def parse_with_openai(pages: list[dict]) -> list[Requirement] | None:
    load_dotenv(ROOT / ".env")
    if not os.getenv("OPENAI_API_KEY"):
        return None
    from openai import OpenAI
    source = "\n\n".join(f"PAGE {p['page']}:\n{p['text']}" for p in pages)
    response = OpenAI().responses.parse(
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        input=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": source}],
        text_format=RequirementSet,
        temperature=0,   # the same guide should give the same checklist every time
    )
    values = (response.output_parsed or RequirementSet(requirements=[])).requirements
    allowed = {x.value for x in RequirementType}
    items = [Requirement(id="", type=item.type, description=item.description, target=item.target, mandatory=item.mandatory,
                         source_page=item.source_page, source_quote=item.source_quote, verification_method=item.verification_method)
             for item in values if item.type in allowed]
    return normalize_requirements(items, pages)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def normalize_requirements(items: list[Requirement], pages: list[dict] | None = None) -> list[Requirement]:
    """Attach measurable parameters, drop duplicates/fragments, renumber.

    Generic rules only: technical values come from the wording itself, and a
    requirement whose quote does not appear on its cited page is kept but
    flagged so the creator can check it before approval.
    """
    page_text = {p["page"]: _key(p["text"]) for p in (pages or [])}
    normalized: list[Requirement] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if len(_key(item.description).split()) < 2 and not (item.target or "").strip():
            continue  # fragment
        text = f"{item.description} {item.target or ''} {item.source_quote}"
        technical = classify_technical(text)
        if item.type in (RequirementType.DURATION, RequirementType.ASPECT, RequirementType.FORMAT) or (
                technical and item.type in (RequirementType.UNSUPPORTED, RequirementType.SUBJECTIVE)):
            if technical:
                item.type, item.parameters, item.verification_method = technical[0], technical[1], "metadata"
        window = opening_window(text)
        if item.type == RequirementType.OPENING or (window is not None and item.type == RequirementType.VISUAL):
            item.type, item.verification_method = RequirementType.OPENING, "visual_retrieval"
            item.parameters = {**item.parameters, "window_seconds": window or 3.0}
        key = (item.type.value, _key(item.target or item.description))
        if key in seen:
            continue
        seen.add(key)
        if page_text and _key(item.source_quote) and _key(item.source_quote) not in page_text.get(item.source_page, ""):
            item.parameters = {**item.parameters, "quote_unverified": True}
        normalized.append(item)
    from document_engine.targets import repair_targets
    return repair_targets([r.model_copy(update={"id": f"R{i:03d}"}) for i, r in enumerate(normalized, 1)])


_OBLIGATION = re.compile(r"\b(must|required|mandatory|need to|needs to|should|include|ensure)\b", re.I)
_STOP = set("the a an and or of to in on for with your you be is are must should include ensure required mandatory need needs it this that as at by from".split())


def completeness_warnings(pages: list[dict], requirements: list[Requirement]) -> list[str]:
    """Obligation sentences in the guide that no extracted requirement covers."""
    covered = " ".join(_key(f"{r.description} {r.target or ''} {r.source_quote}") for r in requirements)
    covered_words = set(covered.split())
    warnings = []
    for page in pages:
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", page["text"]):
            if not _OBLIGATION.search(sentence):
                continue
            words = [w for w in _key(sentence).split() if w not in _STOP and len(w) > 2]
            if words and sum(w in covered_words for w in words) / len(words) < 0.5:
                warnings.append(f"p. {page['page']}: {sentence.strip()[:160]}")
    return warnings
