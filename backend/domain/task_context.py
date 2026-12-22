from typing import Dict, Any
from dataclasses import dataclass, field, asdict
from uuid import uuid4


@dataclass(slots=True)
class TaskContext:
    """
    业务任务的上下任务 各个业务任务的信息都会用TaskContext来保存
    """
    kind: str
    status: str = "active"
    skill: str | None = None
    plan: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    depends_on: str | None = None
    review: dict = field(default_factory=dict)
    slots: Dict[str, Any] = field(default_factory=dict)
    interaction: dict = field(default_factory=dict)
    resources: dict = field(default_factory=dict)
    payload: dict = field(default_factory=dict)
    waiting_job: dict = field(default_factory=dict)
    summary_fingerprint: str | None = None
    summary_turn_id: str | None = None
    confirmed_fingerprint: str | None = None
    action_request_id: str | None = None
    task_id: str = field(default_factory=lambda: uuid4().hex)
    output_mode: str | None = None
    objective: str = ''
    last_question: str = ''
    file_history: dict[str, list[dict]] = field(default_factory=dict)
    constraints: dict = field(default_factory=dict)
    parameter_sources: dict = field(default_factory=dict)
    recovery_history: list[dict] = field(default_factory=list)
    observations: dict[str, dict] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if "flow_id" in data:
            raise ValueError("请先运行 scripts/migrate_agent_tasks.py 迁移旧任务")
        return cls(**data)
