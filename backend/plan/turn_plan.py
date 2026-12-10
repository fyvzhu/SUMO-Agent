from dataclasses import dataclass, field
from enum import Enum
from backend.task.command.models import Command


@dataclass(slots=True)
class TaskTurnPlan:
    commands: list[Command] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "TaskTurnPlan":
        if not isinstance(data, dict) or set(data) != {'commands'} or not isinstance(data['commands'], list):
            raise ValueError('task must contain a commands list')
        return cls(commands=[Command.from_dict(command) for command in data['commands']])


@dataclass
class ChitchatTurnPlan:
    pass


@dataclass(slots=True)
class TurnPlan:
    """
    轮的规划结果(三种任务轨道)---（扩展点，并行处理：后续继续实现）

    """
    task: TaskTurnPlan | None = None  # 业务任务---业务任务的轨道
    chitchat: ChitchatTurnPlan | None = None  # 闲聊的 ----闲聊业务轨道

    @classmethod
    def from_dict(cls, data: dict) -> "TurnPlan":
        if not isinstance(data, dict) or set(data) - {'task', 'chitchat'}:
            raise ValueError('Unknown turn plan field')
        if data.get('chitchat') is not None and data['chitchat'] != {}:
            raise ValueError('chitchat must be an empty object')
        return cls(
            task=TaskTurnPlan.from_dict(data["task"]) if data.get("task") is not None else None,
            chitchat=ChitchatTurnPlan() if data.get("chitchat") is not None else None
        )


class ClarifyReason(str, Enum):
    MISSING_TRACK = "missing_track"
    MULTIPLE_TRACKS = "multiple_tracks"
    MISSING_TASK_COMMANDS = "missing_task_commands"
    MISSING_FOCUSED_OBJECT = "missing_focused_object"
    OBJECT_REQUIRES_INTENT = "object_requires_intent"
    INVALID_TASK_COMMANDS = "invalid_task_commands"
    MULTIPLE_TASK_FLOWS = "multiple_task_flows"
    UNKNOWN_TASK_FLOW = "unknown_task_flow"
    INVALID_PLAN = 'invalid_plan'
    PLAN_SCHEMA = 'plan_schema'
    LLM_CONFIGURATION = 'llm_configuration'
    INVALID_PARAMETERS = 'invalid_parameters'
    LLM_TIMEOUT = 'llm_timeout'
    LLM_CONNECTION = 'llm_connection'
    LLM_AUTHENTICATION = 'llm_authentication'
    LLM_SERVICE = 'llm_service'


@dataclass
class TurnPlanValidationResult:
    valid: bool
    reason: ClarifyReason | None = None
