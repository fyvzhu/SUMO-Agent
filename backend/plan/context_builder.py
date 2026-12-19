"""Small, explicit view of state. Never serialize a TaskContext into a prompt."""

import json
import re
from dataclasses import asdict


def user_goal(state):
    from backend.infrastructure.logging import redact
    from backend.service.path_inputs import split_paths

    if not state.pending_turn:
        return ''
    text = state.pending_turn.user_message.text or ''
    _, _, residual = split_paths(text)
    residual = re.sub(r'(?i)(?<![a-f0-9])[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(?![a-f0-9])',
                      '[已提供资源编号]', residual)
    return ' '.join(redact(residual).split())[:400]


def context(state, flows, target=None):
    task = state.active_task
    current = target or (task.flow_id if task else None)

    def describe(t):
        flow = flows.get_flow_by_id(t.flow_id)
        names = {s.name for s in flow.slots if not s.read_only} if flow else set()
        return dict(
            flow=t.flow_id,
            step=t.step_id,
            slots={k: v for k, v in t.slots.items() if k in names and not k.startswith('_')},
            question=t.interaction.get('text', '')[:300],
            resources={role: ref['filename'] for role, ref in t.resources.items()},
        )

    active = describe(task) if task else None
    pending = [dict(flow=t.flow_id, step=t.step_id, task_id=t.task_id) for t in state.paused_tasks]
    focus = state.focused_object.to_dict() if state.focused_object else None
    catalog = []
    for flow in flows.flows:
        if not flow.routable or flow.id.startswith('system_'):
            continue
        info = dict(id=flow.id, name=flow.name, description=flow.description)
        if not current or flow.id == current:
            info.update(
                instructions=flow.instructions, slots=[asdict(s) for s in flow.slots if not s.read_only]
            )
        catalog.append(info)
    return tuple(
        json.dumps(item, ensure_ascii=False) for item in (active, pending, focus, dict(flows=catalog))
    )
