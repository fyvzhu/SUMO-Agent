"""One bounded second opinion for risky decisions. Corrections are proposals only."""
import asyncio
import json
import re
from pathlib import Path

from pydantic import StrictBool, create_model

from backend.engine.model_errors import model_failure_reason
from backend.infrastructure.logging import logger
from backend.plan.context_builder import facts, user_goal
from backend.plan.contracts import SELECTOR, operations
from backend.plan.schema import StrictPayload, slot_schema
from backend.plan.turn_plan import TaskTurnPlan, TurnPlan
from backend.prompts.loader import load_prompt
from backend.task.command.models import SetSlotsCommand, StartFlowCommand


# A reviewer can never select another file, change an output destination or control a task.
PROTECTED = frozenset({
    'output_dir', 'network_id', 'network_reference', 'network_name', 'other_network_id',
    'demand_id', 'demand_reference', 'selection_index', 'upload_role', 'upload_id', 'scope_all',
})


def risk(flow_id, known, draft, text, resource_count):
    selector = SELECTOR[flow_id]
    for key in (selector, 'area_mode'):
        if key in draft and known.get(key) and known[key] != draft[key]:
            return '操作切换'
    if flow_id == 'network_query' and re.search('绘制|画图|高亮|底图|差异图|连接图', text):
        if not draft.get('view') and draft.get(selector) != 'visualize':
            return '核对图文输出'
    if resource_count > 2 or re.search('比例|绕行|单向|高亮|连接|权限|改为|改成', text):
        return '复杂参数或文件'
    return ''


def _proposal(start, slots):
    commands = [start] if start else []
    if slots:
        commands.append(SetSlotsCommand('set_slots', slots))
    return TurnPlan(task=TaskTurnPlan(commands))


async def review_plan(planner, state, flows, plan):
    if plan.chitchat or not plan.task or not plan.task.commands:
        return plan
    commands = plan.task.commands
    start = commands[0] if isinstance(commands[0], StartFlowCommand) else None
    if any(not isinstance(c, SetSlotsCommand) for c in commands[int(bool(start)):]):
        return plan
    task = state.active_task
    flow_id = start.flow if start else (task.flow_id if task else None)
    if flow_id not in SELECTOR or not flows.get_flow_by_id(flow_id):
        return plan
    same = task and task.flow_id == flow_id and not (start and start.new_task)
    known = task.slots if same else {}
    inputs = facts(task) if same else {}
    draft = {k: v for c in commands if isinstance(c, SetSlotsCommand) for k, v in c.slots.items()}
    current = user_goal(state)
    selector = SELECTOR[flow_id]
    # A category alone is not permission to guess a specific query or mutation.
    goal = current.replace('[已提供资源编号]', '').strip()
    if start and not same and re.fullmatch(r'(?:请|帮我|我想|要|想要)*(?:查询|修改)(?:车流|路网)[。！!？?]?', goal):
        return _proposal(start, {k: v for k, v in draft.items() if k in PROTECTED})
    if not start and not draft.keys() - PROTECTED:
        return plan
    if state.pending_turn:
        from backend.service.path_inputs import split_paths
        from backend.infrastructure.logging import redact
        files, _, _ = split_paths(state.pending_turn.user_message.text or '')
        if files:
            inputs['pending_files'] = [redact(Path(f).name)[:120] for f in files[:12]]
    check = planner.validator.validate(state, plan, flow_list=flows)
    reason = risk(flow_id, known, draft, (task.objective + '\n' if same else '') + current,
                  len(inputs.get('resources', {})) + len(inputs.get('pending_files', [])))
    if task and start and task.flow_id != flow_id:
        reason = '任务切换'
    if not check.valid:
        reason = '参数诊断：' + check.reason.value
    if not reason:
        return plan
    schema = slot_schema(flows, flow_id, exclude=PROTECTED)
    review = create_model('SpecialistReview', __base__=StrictPayload,
                          accept=(StrictBool, ...), corrections=(schema | None, ...), clear=(list[str], ...))
    data = dict(flow=flow_id, reason=reason, selector=selector, operations=operations(flow_id),
                current=current, evidence=inputs,
                known={k: v for k, v in known.items() if k in schema.model_fields},
                draft={k: v for k, v in draft.items() if k in schema.model_fields})
    logger.info('[按需复核] 业务={} 触发原因={}，核对用户要求与本轮参数。', flow_id, reason)
    try:
        async with asyncio.timeout(25):
            result = await planner._structured(
                {'user_message': json.dumps(data, ensure_ascii=False)}, review,
                load_prompt('agent_specialist'), attempts=1)
        if result.accept:
            logger.info('[按需复核] 专家接受原决策，继续服务端校验。')
            return plan
        changes = result.corrections.model_dump(exclude_none=True) if result.corrections else {}
        clear = set(result.clear)
        if (not clear <= draft.keys() & schema.model_fields.keys() or clear & changes.keys()
                or not (clear or changes) or (not current and changes)):
            raise ValueError('Invalid correction scope')
        for key in ('nx', 'ny', 'lanes', 'num_lanes', 'vehicle_count'):
            if key in changes and changes[key] != draft.get(key):
                if not re.search(r'(?<![\d.])' + re.escape(str(changes[key])) + r'(?![\d.])', current):
                    raise ValueError('Unsupported quantity')
        corrected = {k: v for k, v in draft.items() if k not in clear} | changes
        candidate = _proposal(start, corrected)
        if not planner.validator.validate(state, candidate, flow_list=flows).valid:
            raise ValueError('Invalid corrected plan')
        logger.info('[按需复核] {} 建议调整字段 {}，已通过命令校验。', flow_id, sorted(clear | changes.keys()))
        return candidate
    except Exception as exc:
        reason = model_failure_reason(exc)
        if not reason and not isinstance(exc, (ValueError, RuntimeError, OSError)):
            raise
        logger.warning('[按需复核] {} 建议不可用 {}，原决策仍须通过服务端校验。', flow_id, reason or type(exc).__name__)
        return plan
