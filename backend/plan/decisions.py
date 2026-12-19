"""Structured messages exchanged by the LangChain roles. No mutating actions."""
from typing import Literal

from pydantic import model_validator

from backend.plan.schema import StrictPayload


Tool = Literal[
    'summary', 'search_roads', 'road_details', 'vehicle_total', 'vehicle_types',
    'od_distribution', 'time_distribution', 'edge_usage', 'vehicle_route', 'turn_ratio',
    'preview_reroute', 'lane_details', 'connections', 'search_junctions',
]


class ReadStep(StrictPayload):
    tool: Tool
    depends_on: list[Tool]


class AgentDecision(StrictPayload):
    action: Literal['inspect', 'query', 'preview', 'ask_user', 'finish', 'analyze']
    steps: list[ReadStep]
    slot: str | None
    question: str | None

    @model_validator(mode='after')
    def consistent(self):
        if self.action == 'ask_user':
            if not self.slot or self.steps:
                raise ValueError('Choose one missing field without tools')
        elif self.slot is not None or self.question is not None:
            raise ValueError('Only ask_user can specify a question')
        if (self.action not in ('ask_user', 'finish')) != bool(self.steps):
            raise ValueError('Provide steps for tool actions only')
        return self


class Clarification(StrictPayload):
    slot: str
    question: str


class Review(StrictPayload):
    verdict: Literal['supported', 'replan', 'insufficient']
    evidence: list[Tool]
    gap: str | None


class Analysis(StrictPayload):
    evidence: list[Tool]
    conclusion: str


ROLES = {
    'clarifier': (Clarification, 'agent_clarifier'),
    'planner': (AgentDecision, 'agent_decision'),
    'verifier': (Review, 'agent_review'),
    'analyst': (Analysis, 'agent_analysis'),
}
