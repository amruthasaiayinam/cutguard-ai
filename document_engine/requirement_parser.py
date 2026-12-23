from __future__ import annotations
import re
from document_engine.technical import classify_technical, opening_window
from schemas import Requirement, RequirementType


# Generic action stems: a requirement describing something being *done*
# is routed to the stricter activity rule (more supporting frames needed).
ACTION_VERBS = r"\b(cut|chop|slic|cook|bak|fry|grill|prepar|pour|mix|stir|whisk|mak|assembl|unbox|open|apply|demonstrat|spray|tast|drink|eat|wear|try|install|pack|wrap|serv)\w*"


INSTRUCTION = r"\b(must|required|include|show|feature|capture|highlight|mandatory)\b"
QUALIFIER_WORDS = set("required requirement mandatory must should be in the a an final reel video post content shot this it is".split())


def _target(rtype: RequirementType, params: dict) -> str:
    if rtype == RequirementType.DURATION:
        lo, hi = params.get("min_seconds"), params.get("max_seconds")
        return f"{lo:g}-{hi:g} seconds" if lo is not None and hi is not None else (f"at least {lo:g} seconds" if lo is not None else f"at most {hi:g} seconds")
    if rtype == RequirementType.ASPECT:
        return params.get("aspect") or params.get("orientation", "")
    return " or ".join(x.upper() for x in params.get("extensions", []))

def _repair_layout(text: str) -> str:
    """Undo PDF line wrapping and drop layout-only lines (generic rules).

    * a line that does not end a sentence and is followed by a line starting
      in lower case is the same sentence, so the two are joined;
    * short ALL-CAPS lines and page counters ("02 / 04") are headings.
    """
    lines = [line.strip() for line in text.splitlines()]
    kept: list[str] = []
    for line in lines:
        if not line:
            continue
        letters = [c for c in line if c.isalpha()]
        if re.fullmatch(r"[\d\s/|.-]+", line) or (letters and all(c.isupper() for c in letters) and len(line.split()) <= 8 and not re.search(r'["“]', line)):
            kept.append("")  # heading acts as a paragraph break
            continue
        if kept and kept[-1] and not re.search(r'[.!?:;"”]$', kept[-1]) and line[0].islower():
            kept[-1] = f"{kept[-1]} {line}"
        else:
            kept.append(line)
    return "\n".join(kept)


def _sentences(text: str) -> list[str]:
    text = _repair_layout(text)
    # A campaign message often includes sentence punctuation itself. Protect
    # quoted spans before splitting so “Sweet Coffee. Sweet Moments.” stays
    # one citable requirement rather than two fragments.
    protected: list[str] = []
    def stash(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"__QUOTE_{len(protected) - 1}__"
    masked = re.sub(r'[“"](?:.*?)[”"]', stash, text)
    chunks = re.split(r"(?<=[.!?])\s+|\n+", masked)
    def restore(chunk: str) -> str:
        for index, quote in enumerate(protected):
            chunk = chunk.replace(f"__QUOTE_{index}__", quote)
        return re.sub(r"\s+", " ", chunk).strip()
    return [restore(x) for x in chunks if len(restore(x)) > 8]

def parse_requirements(pages: list[dict]) -> list[Requirement]:
    """Conservative local parser. It extracts only claims supported by a quote.

    Ambiguous or aesthetic statements are deliberately routed to human review.
    """
    requirements: list[Requirement] = []
    seen: set[tuple[str, str]] = set()
    for page in pages:
        # Layout-oriented PDFs commonly split label and value across lines.
        # Handle these deterministic delivery fields before sentence routing.
        page_text = re.sub(r"\s+", " ", page["text"])
        # Label/value fields ("Aspect ratio 9:16", "File format MP4 or MOV").
        label_patterns = [
            r"Duration\s*:?\s*[^.]{0,40}?\d+(?:\.\d+)?\s*(?:[–-]|to)?\s*(?:\d+(?:\.\d+)?)?\s*(?:seconds?|secs?|s)\b",
            r"Aspect ratio\s*:?\s*\d{1,2}\s*[:x/]\s*\d{1,2}(?:\s*(?:vertical|horizontal|portrait|landscape|square))?",
            r"(?:File )?format\s*:?\s*(?:(?:MP4|MOV|M4V|WEBM|MKV|AVI)(?:\s*(?:,|or|/|and)\s*)?)+",
        ]
        for pattern in label_patterns:
            match = re.search(pattern, page_text, re.IGNORECASE)
            technical = classify_technical(match.group(0)) if match else None
            if not technical:
                continue
            rtype, params = technical
            key = (rtype.value, str(sorted(params.items())))
            if key not in seen:
                seen.add(key)
                requirements.append(Requirement(id=f"R{len(requirements)+1:03d}", type=rtype, description=match.group(0), target=_target(rtype, params),
                                                source_page=page["page"], source_quote=match.group(0), verification_method="metadata", parameters=params))
        for sentence in _sentences(page["text"]):
            low = sentence.lower()
            rtype = None; target = None; method = "human_review"; params = {}
            technical = classify_technical(sentence)
            # Generic heading filter: short lines with no instruction verb.
            quoted_text = '"' in sentence or "“" in sentence
            if not technical and len(low.split()) <= 4 and not re.search(INSTRUCTION, low) and not quoted_text:
                continue
            # "Required in final Reel." only restates an obligation; it names no content.
            if not technical and not quoted_text and not [w for w in re.findall(r"[a-z]+", low) if w not in QUALIFIER_WORDS]:
                continue
            if technical:
                rtype, params = technical
                method = "metadata"
                target = _target(rtype, params)
                if (rtype.value, str(sorted(params.items()))) in seen:
                    continue
                seen.add((rtype.value, str(sorted(params.items()))))
            elif (any(w in low for w in ["tagline", "headline", "copy", "text", "message", "readable", "legible"]) or any(q in sentence for q in ['"', '“'])) and ('"' in sentence or '“' in sentence):
                quoted = re.search(r'["“]([^"”]+)["”]', sentence)
                if quoted: rtype, target, method = RequirementType.TEXT, quoted.group(1), "ocr"
            elif opening_window(sentence) is not None or re.search(r"\b(?:opening|open with|start with|first shot)\b", low):
                rtype, target, method = RequirementType.OPENING, sentence, "visual_retrieval"
                params = {"window_seconds": opening_window(sentence) or 3.0}
            elif re.search(INSTRUCTION, low):
                rtype = RequirementType.ACTIVITY if re.search(ACTION_VERBS, low) else RequirementType.VISUAL
                target, method = sentence, "visual_retrieval"
            elif any(w in low for w in ["warm", "cinematic", "engaging", "creative", "atmosphere", "pacing"]):
                rtype, target = RequirementType.SUBJECTIVE, sentence
            if rtype and (rtype.value, target or sentence) not in seen:
                seen.add((rtype.value, target or sentence))
                requirements.append(Requirement(id=f"R{len(requirements)+1:03d}", type=rtype, description=sentence,
                    target=target, source_page=page["page"], source_quote=sentence, verification_method=method, parameters=params))
    return requirements
