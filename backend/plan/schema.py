"""Typed, flat model decisions; the server constructs the internal track containers.

LangChain with_structured_output/Pydantic constrains the model API.
Slots are derived from registered Flow declarations, not a second SUMO parameter list.
"""

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    create_model,
    model_validator,
)

from backend.plan.turn_plan import ChitchatTurnPlan, TaskTurnPlan, TurnPlan
from backend.task.command.models import Command
from backend.task.flow.flows import FlowsList


class StrictPayload(BaseModel):
    model_config = ConfigDict(extra='forbid')


class StartPayload(StrictPayload):
    command: Literal['start_flow']
    flow: str = Field(description='可用流程 ID')
    new_task: StrictBool | None = Field(
        default=None, description='仅用户明确要求另外新建独立任务时为 true，补参或切换任务时留空'
    )


class SlotsPayload(StrictPayload):
    command: Literal['set_slots']
    slots: Any

    @model_validator(mode='after')
    def has_updates(self):
        if not self.slots.model_dump(exclude_none=True):
            raise ValueError('set_slots requires at least one explicit value')
        return self


class CancelPayload(StrictPayload):
    command: Literal['cancel_flow']


class ResumePayload(StrictPayload):
    command: Literal['resume_flow']
    flow: str | None = Field(default=None, description='指定恢复的流程 ID；未指定则 null')
    task_id: str | None = Field(
        default=None, description='仅在同类挂起任务中明确选择某个任务实例时填写其已有 ID'
    )


class DecisionPayload(StrictPayload):
    routes: list[Literal['task', 'chitchat']] = Field(
        description='任务执行选 task，普通对话或解释选 chitchat；明确多意图可同时选择；不确定则空数组'
    )
    commands: list[Any]

    @model_validator(mode='after')
    def consistent_routes_and_commands(self):
        if len(set(self.routes)) != len(self.routes):
            raise ValueError('Duplicate route')
        if ('task' in self.routes) != bool(self.commands):
            raise ValueError('Commands are required exactly when task is selected')
        controls = [(index, cmd) for index, cmd in enumerate(self.commands) if cmd.command != 'set_slots']
        if len(controls) > 1 or (controls and controls[0][0] != 0):
            raise ValueError('Use at most one control command, before slot updates')
        if controls and controls[0][1].command in {'cancel_flow', 'resume_flow'} and len(self.commands) != 1:
            raise ValueError('cancel_flow/resume_flow must be the only command')
        return self


class IdleDecision(DecisionPayload):
    @model_validator(mode='after')
    def require_task_before_slots(self):
        if self.commands and self.commands[0].command == 'set_slots':
            raise ValueError('当前没有进行中的任务。新任务须先 start_flow，再 set_slots。')
        return self


def slot_schema(flows: FlowsList, target=None, *, exclude=()):
    from backend.skill_runtime.demand_models import VehicleShare
    number = StrictInt | StrictFloat
    types = {
        'vehicle_share': VehicleShare,
        'text': StrictStr,
        'number': number,
        'boolean': StrictBool,
        'list': list[JsonValue],
        'any': JsonValue,
    }
    declarations = {
        slot.name: slot
        for flow in flows.flows
        if flow.routable and not flow.id.startswith('system_') and (target is None or flow.id == target)
        for slot in flow.slots
        if not slot.read_only and slot.name not in exclude
    }
    fields = {
        name: (
            (
                Literal[tuple(slot.choices)]
                if slot.choices
                else (
                    list[types.get(slot.item_type, JsonValue)]
                    if slot.type == 'list' and slot.item_type
                    else types.get(slot.type, types['any'])
                )
            )
            | None,
            Field(default=None, description=(slot.description or slot.label or name) + '；用户未提供则 null'),
        )
        for name, slot in sorted(declarations.items())
    }
    return create_model('SlotUpdates', __base__=StrictPayload, **fields)


def build_decision_schema(flows: FlowsList, target=None, *, idle=False) -> type[DecisionPayload]:
    slots = slot_schema(flows, target)
    updates = create_model(
        'SetSlots',
        __base__=SlotsPayload,
        slots=(slots, Field(description='只填写本轮用户明确提供的值，其他字段为 null')),
    )
    command = StartPayload | updates | CancelPayload | ResumePayload
    return create_model(
        'TurnDecision',
        __base__=IdleDecision if idle else DecisionPayload,
        commands=(
            list[command],
            Field(
                description=(
                    '当前无任务，新任务先 start_flow 后 set_slots'
                    if idle
                    else '先 start_flow 后 set_slots；继续补参只用 set_slots；取消或恢复单独执行'
                )
            ),
        ),
    )


def decision_to_plan(decision: DecisionPayload) -> TurnPlan:
    commands = []
    for item in decision.commands:
        raw = {'command': item.command}
        if item.command == 'start_flow' or (item.command == 'resume_flow' and item.flow is not None):
            raw['flow'] = item.flow
        if item.command == 'start_flow' and item.new_task:
            raw['new_task'] = True
        if item.command == 'resume_flow' and item.task_id:
            raw['task_id'] = item.task_id
        if item.command == 'set_slots':
            raw['slots'] = item.slots.model_dump(exclude_none=True)
        commands.append(Command.from_dict(raw))
    return TurnPlan(
        task=TaskTurnPlan(commands) if 'task' in decision.routes else None,
        chitchat=ChitchatTurnPlan() if 'chitchat' in decision.routes else None,
    )
