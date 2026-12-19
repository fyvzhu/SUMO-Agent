from typing import Dict, Any
from dataclasses import dataclass, field, asdict
from uuid import uuid4


@dataclass(slots=True)
class TaskContext:
    """
    业务任务的上下任务 各个业务任务的信息都会用TaskContext来保存
    """
    flow_id: str  # 业务流程的流程ID
    step_id: str | None = None  # 业务流程下步骤ID
    slots: Dict[str, Any] = field(default_factory=dict)
    interaction: dict = field(default_factory=dict)
    resources: dict = field(default_factory=dict)
    payload: dict = field(default_factory=dict)
    summary: str = ''
    waiting_job: dict = field(default_factory=dict)
    summary_fingerprint: str | None = None
    summary_turn_id: str | None = None
    confirmed_fingerprint: str | None = None
    action_request_id: str | None = None
    task_id: str = field(default_factory=lambda: uuid4().hex)
    resume_on_request: bool = False
    objective: str = ''
    last_question: str = ''

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskContext":
        return cls(
            flow_id=data["flow_id"],
            objective=data.get('objective', ''),
            last_question=data.get('last_question', ''),
            step_id=data.get("step_id"),
            slots=dict(data.get("slots", {})),
            interaction=dict(data.get('interaction', {})), resources=dict(data.get('resources', {})),
            payload=dict(data.get('payload', {})), summary=data.get('summary', ''),
            waiting_job=dict(data.get('waiting_job', {})),
            summary_fingerprint=data.get('summary_fingerprint'),
            summary_turn_id=data.get('summary_turn_id'),
            confirmed_fingerprint=data.get('confirmed_fingerprint'),
            action_request_id=data.get('action_request_id'),
            task_id=data.get('task_id') or uuid4().hex,
            resume_on_request=data.get('resume_on_request', False),
        )


@dataclass(slots=True)
class SystemContext:  # 系统上下文：模版【各个子类系统上下文的通用属性】
    """
    系统流程上下文
    """
    flow_id: str  # 系统流程的流程ID(system_task_started)
    step_id: str | None = None  # 系统流程的步骤ID(start)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SystemContext":
        clz = FLOW_ID_TO_CONTEXT_CLASS[data['flow_id']]
        return clz(**data)


@dataclass(slots=True)
class StartedSystemContext(SystemContext):
    started_flow_id: str = ""
    started_flow_name: str = ""


@dataclass(slots=True)
class InterruptedSystemContext(SystemContext):
    interrupted_flow_id: str = ""  # 中断老业务流程的ID
    interrupted_flow_name: str = ""  # 中断老业务流程的名字
    started_flow_id: str = ""  # 开始新业务流程ID
    started_flow_name: str = ""  # 开始新业务流程名字


@dataclass(slots=True)
class ResumedSystemContext(SystemContext):
    resumed_flow_id: str = ""  # 恢复业务流程的ID(中断的业务流程)
    resumed_flow_name: str = ""  # 恢复业务流程的名字(中断的业务流程)


@dataclass(slots=True)
class CanceledSystemContext(SystemContext):
    canceled_flow_id: str = ""
    canceled_flow_name: str = ""


@dataclass(slots=True)
class CollectedSystemContext(SystemContext):
    slot_name: str = ""
    response: Dict[str, Any] = field(default_factory=dict)


FLOW_ID_TO_CONTEXT_CLASS: Dict[str, Any] = {
    "system_task_started": StartedSystemContext,
    "system_task_resumed": ResumedSystemContext,
    "system_collect_information": CollectedSystemContext,
    "system_task_interrupted": InterruptedSystemContext,
    "system_task_canceled": CanceledSystemContext
}
