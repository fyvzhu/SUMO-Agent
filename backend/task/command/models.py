from dataclasses import dataclass, field
from typing import Any, Dict


@dataclass
class Command:
    command: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Command":
        if not isinstance(data, dict) or not isinstance(data.get('command'), str):
            raise ValueError('Command must be an object with a command name')
        clz = COMMAND_NAME_TO_CLASS.get(data['command'])
        if clz is None:
            raise ValueError(f"Unknown command: {data.get('command')}")
        return clz(**{key: value for key, value in data.items() if key != 'command'}, command=data['command'])


@dataclass
class StartFlowCommand(Command):
    flow: str  # 开启的新的业务流程的流程ID(LLM提供你的，你给了一份可用的流程清单：available_flows_json)


@dataclass
class SetSlotsCommand(Command):
    slots: Dict[str, Any]


@dataclass
class CancelFlowCommand(Command):
    pass


@dataclass
class ResumeFlowCommand(Command):
    flow: str | None = None  # 恢复指定的业务流程或者当前活跃的业务流程（LLM生成的，你给了interrupted_tasks_json）


COMMAND_NAME_TO_CLASS = {
    "start_flow": StartFlowCommand,
    "set_slots": SetSlotsCommand,
    "cancel_flow": CancelFlowCommand,
    "resume_flow": ResumeFlowCommand,
}

if __name__ == '__main__':
    # c = CancelFlowCommand(command="xxxx")
    c = Command(command="xxxx")

    print(isinstance(c, StartFlowCommand))
