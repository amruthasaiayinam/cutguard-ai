from agents.requirements_agent import RequirementsAgent
from schemas import Requirement, RequirementType


def test_requirements_agent_emits_staged_events_and_provenance(monkeypatch):
    # Unit tests must not depend on a paid external model or network access.
    monkeypatch.setattr("agents.requirements_agent.parse_with_openai", lambda pages: [
        Requirement(id="R001", type=RequirementType.TEXT, description="Campaign tagline", target="Sweet Coffee", source_page=2, source_quote="campaign tagline", verification_method="ocr"),
        Requirement(id="R002", type=RequirementType.DURATION, description="15-25 seconds", source_page=3, source_quote="15-25 seconds", verification_method="metadata"),
    ])
    agent = RequirementsAgent()
    requirements, events = agent.run_pages([
        {"page": 2, "text": 'The campaign tagline must read “Sweet Coffee. Sweet Moments.”.'},
        {"page": 3, "text": "Deliver the video between 15 and 25 seconds."},
    ])
    assert [event.progress for event in events] == [0.1, 0.45, 0.75, 1.0]
    assert events[-1].state == "complete"
    assert requirements[0].source_page == 2
    assert any(item.type == RequirementType.DURATION for item in requirements)
