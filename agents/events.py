from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

StageName = Literal["requirements", "video_analysis", "verification"]

@dataclass(frozen=True)
class AgentEvent:
    stage: StageName
    message: str
    progress: float
    state: Literal["started", "running", "complete", "error"] = "running"
