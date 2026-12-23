"""Derive the available decisions from the registry and the latest validation."""

import re
from typing import Literal

from pydantic import Field, create_model

from backend.agent.parameters import StrictPayload
from backend.domain.interaction import numbered_choices
from backend.skill_runtime.registry import task_spec


def group(task):
    req = task.interaction
    if req.get('role'):
        return 'resource'
    if req.get('slot') in ('output_mode', 'output_dir'):
        return 'output'
    if req.get('slot') in (task_spec(task.kind).selector, 'area_mode'):
        return 'operation'
    return 'parameter'


def numbered_reply(turn):
    task = turn.state.active_task
    return bool(task and numbered_choices(task.interaction) and turn.text.strip().isdigit())


def presentation_schema(task):
    items = task.interaction.get('items', ())
    labels = tuple(item['label'] for item in items)
    if not labels or len(labels) != len(set(labels)):
        return None
    return create_model(
        'AskClarification',
        __base__=StrictPayload,
        reason=(Literal['missing_parameter','ambiguous_intent','method_selection','invalid_parameter',
                        'file_mismatch','ambiguous_resource','scope_selection','conflicting_information'],
                Field(description='当前具体缺口')),
        labels=(list[Literal[labels]],
                Field(min_length=1, description='按展示顺序登记候选原名')),
        markdown=(str, Field(description='完整用户回复。每项单独一行，格式为 1. **原名**：自主说明')),
    )


def presentation(task, args):
    """Validate formatting only. Routing comes from typed labels, never inferred from prose."""
    items = {item['label']: item for item in task.interaction.get('items', [])}
    labels = args.labels
    if not labels or not set(labels) <= items.keys() or len(labels) != len(set(labels)):
        raise ValueError('missing_or_duplicate_choices')
    if task.interaction.get('slot')=='strategies' and labels != list(items):
        raise ValueError('present_all_strategies_in_order')
    lines = re.findall(r'^ *(\d+)[.、)）] *(.+)$', args.markdown, re.M)
    if len(lines) != len(labels):
        raise ValueError('choice_count_mismatch')
    for index, ((ordinal, title), label) in enumerate(zip(lines, labels), 1):
        title = title.replace('**', '').replace('`', '').strip()
        if str(index) != ordinal or not re.match(re.escape(label) + r'(?:$|[：:，。 （—-])', title):
            raise ValueError('choice_label_or_order_mismatch')
    return task.interaction['id'], [items[label] for label in labels]
