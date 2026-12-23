"""A reviewer reports contradictions; it has no authority to mutate a task."""
from typing import Literal

from pydantic import BaseModel, Field


class Review(BaseModel):
    verdict: Literal['accept', 'missing_task', 'incomplete_options', 'missing_binding',
                     'wrong_operation', 'wrong_skill', 'ambiguous_intent', 'ambiguous_resource',
                     'unsupported_claim', 'scope_mismatch',
                     'parameter_mismatch', 'missing_execution', 'conflicting_information']
    candidate_operations: list[str] = Field(default_factory=list)
    affected_fields: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    recommended_action: Literal['accept', 'repair_parameters', 'reselect_operation',
                                'reselect_skill', 'inspect_resource', 'rebind_resource',
                                'clarify_user', 'replan', 'retry_tool', 'revise_response',
                                'stop'] = 'accept'


class Conflict(ValueError):
    """Invalid proposed action, before any side effects."""

    def __init__(self, code, fields, evidence, action='repair_parameters'):
        super().__init__(code)
        self.issue = dict(issue=code, affected_fields=list(fields), evidence=evidence,
                          recommended_action=action)
