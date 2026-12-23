"""Project only the current user's task and tool evidence to the model."""
import json
import re

from backend.infrastructure.logging import redact
from backend.agent.evidence import facts
from .guidance import group
from backend.agent.skill_discovery import choices
from backend.prompts.loader import context_prompt
from backend.domain.interaction import numbered_choices
from backend.skill_runtime.operation_labels import AREA_LABELS
from backend.skill_runtime.registry import NETWORK, task_spec


def safe(value):
    if isinstance(value, dict):
        return {k: safe(v) for k, v in value.items()
                if k not in {'output_dir', 'source_file', 'demand_file', 'path', 'local_path', 'origin_path'}
                and not k.endswith('sha256') and not k.startswith('_')}
    if isinstance(value, (list, tuple)):
        return [safe(x) for x in value[:100]]
    if isinstance(value, str):
        return redact(re.sub(r'(?i)[a-z]:[\\/][^\n，；]*', '[本地路径]', value))[:6000]
    return value


def dumps(value):
    return json.dumps(safe(value), ensure_ascii=False, default=str)


def terminal_facts(event):
    """The result card owns quantities. Expose comparable observations to the narrator."""
    result = event.get('result') or {}
    if result.get('type') != 'experiment':
        return dumps(event)
    info = result['metadata']['experiment']
    rows = info['summary']
    comparison = {}
    for key in ('att', 'awt', 'aql', 'completion'):
        values = {r[key] for r in rows}
        if None in values:
            comparison[key] = '有未完成样本，无法比较'
            continue
        ordered = sorted(values, reverse=key == 'completion')
        comparison[key] = ' 优于 '.join(
            ' 与 '.join(r['strategy'] for r in rows if r[key] == value)
            for value in ordered
        )
    return dumps(dict(
        status=event['status'], primary=info['primary'], baseline=info['baseline'],
        观测均值比较=comparison, 注意事项=info['limitations'],
        要求='结合完成率解释本次观测局限。仅用简短中文段落，不列数字、表格或编号，明细已自动展示。'
    ))


def operation(task):
    if task.kind == NETWORK and task.slots.get('network_type') == 'real':
        return task.slots.get('area_mode')
    return task.slots.get(task_spec(task.kind).selector)


def requirements(task):
    req = task.interaction
    public = {k: v for k, v in req.items() if k not in {'items', 'presented', 'text', 'id', 'directory'}}
    if req.get('items'):
        public['group'] = group(task)
        public['options'] = [item['label'] for item in req['items']]
        public['visible_choices'] = {str(i): item['label'] for i, item in numbered_choices(req).items()}
    if task.output_mode:
        public['output'] = task.output_mode
        public['has_custom_path'] = bool(task.slots.get('output_dir'))
    return public


def project(task):
    if not task:
        return None
    return dict(task_id=task.task_id, skill=task.skill, status=task.status, plan=task.plan,
                operation=operation(task), constraints=task.constraints,
                sources={k: v for k,v in task.parameter_sources.items() if k in task.slots},
                repairs=task.recovery_history[-3:], parameters=task.slots, evidence=facts(task),
                requirements=requirements(task), last_question=task.last_question,
                history=[dict(user=row.get('user'), answer=row.get('answer')) for row in task.history[-3:]],
                objective=task.objective, waiting=bool(task.waiting_job))


def operation_names(name):
    # Expose the meaning of each choice, never the other operations' parameter schemas.
    return {key: (spec.get('label') if isinstance(spec, dict) else None)
                 or AREA_LABELS.get(key, '简化路网' if key == 'simplified' else key)
            for key, spec in choices(name).items()}


def context(turn):
    state = turn.state
    data = dict(input=turn.event, active=project(state.active_task),
                suspended=[dict(task_id=t.task_id, skill=t.skill, goal=t.objective[:250],
                                dependency=t.depends_on, status=t.status, waiting=bool(t.waiting_job)) for t in state.paused_tasks],
                unbound=turn.workspace.current_ids,
                resume_deferred=turn.defer_resume, stalled=turn.stalled,
                bindings={rid:turn.workspace.candidates(rid) for rid in turn.workspace.current_ids}
                         if state.active_task else {},
                recovery=turn.recovery.feedback,
                operations={name: operation_names(name) for name in sorted(turn.read)},
                authorized=turn.approved, ready=turn.ready, query_ready=turn.query_ready,
                queried=turn.queried, confirming=turn.confirming, committed=turn.committed,
                output_choice=turn.output_choice, remaining_tools=turn.recovery.MAX_CALLS-turn.recovery.calls)
    return context_prompt(dumps(data), has_task=bool(state.active_task), read=bool(turn.read),
                          final=turn.committed or turn.confirming)
