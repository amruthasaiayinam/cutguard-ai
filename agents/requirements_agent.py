from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from document_engine.pdf_extractor import extract_pdf
from document_engine.requirement_parser import parse_requirements
from document_engine.llm_parser import parse_with_openai
from schemas import Requirement
from agents.events import AgentEvent


class RequirementsAgent:
    """Turns PDF source data into reviewable, quoted requirements.

    This is deliberately a bounded local agent: it has no tool execution
    capability and calls only the PDF extractor and deterministic parser.
    """

    name = "requirements_agent"

    def events_for_pages(self, pages: list[dict]) -> Iterator[AgentEvent]:
        yield AgentEvent("requirements", "Reading page-indexed brand-guide text", 0.1, "started")
        yield AgentEvent("requirements", f"Parsing requirements from {len(pages)} pages", 0.45)
        requirements = parse_with_openai(pages)
        mode="structured OpenAI extraction" if requirements is not None else "local conservative fallback"
        if requirements is None: requirements=parse_requirements(pages)
        yield AgentEvent("requirements", f"Used {mode}", .75)
        yield AgentEvent("requirements", f"Prepared {len(requirements)} quoted requirements for approval", 1.0, "complete")
        return requirements

    def run_pages(self, pages: list[dict]) -> tuple[list[Requirement], list[AgentEvent]]:
        """Run and materialize events for Streamlit or CLI callers."""
        stream = self.events_for_pages(pages)
        events: list[AgentEvent] = []
        while True:
            try:
                events.append(next(stream))
            except StopIteration as stop:
                return stop.value, events

    def run_pdf(self, pdf_path: str | Path) -> tuple[list[Requirement], list[AgentEvent]]:
        return self.run_pages(extract_pdf(pdf_path))
