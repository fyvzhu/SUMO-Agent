"""A successful call alone does not prove that a specific problem was fixed."""
from backend.agent.context_builder import operation
from backend.infrastructure.logging import logger


def verify(turn, result):
    task = turn.state.active_task
    if not task or not isinstance(result, dict):
        return
    if result.get('rejected_input') or result.get('unbound_input'):
        return
    requirements = result.get('requirements', {})
    missing = set(requirements.get('questions', {})) | {requirements.get('slot')}
    for item in task.recovery_history:
        if item.get('outcome') != 'pending':
            continue
        issue = item['issue']
        fields = set(item.get('fields', []))
        if issue == 'wrong_skill':
            fixed = task.skill != item['skill'] and bool(operation(task))
        elif issue == 'wrong_operation':
            fixed = bool(operation(task)) and operation(task) != item['operation']
        elif item.get('category') or issue == 'invalid_parameters' or item['tool'] == 'bind_resource':
            # A successful check must cover this operation and these exact roles/fields.
            if not (result.get('ready') or result.get('tool')) or item.get('operation') != operation(task):
                continue
            if item['tool'] == 'bind_resource' or item.get('category') in ('E08','E09','E10'):
                available = {*task.resources, *task.slots.get('inputs', {})}
                if item.get('category') == 'E10':
                    available.update(task.slots)
                fixed = bool(fields) and fields <= available
            elif item.get('detail_code') == 'conflicting_quantities':
                fixed = len(fields & task.slots.keys()) == 1
            else:
                fixed = bool(fields) and fields <= task.slots.keys() and not fields.intersection(missing)
                if item.get('category') == 'E06':
                    fixed = fixed and all(
                        task.parameter_sources.get(k, {}).get('normalized_value') == task.slots[k]
                        for k in fields)
        else:
            continue
        if fixed:
            item['outcome'] = 'resolved'
            logger.bind(session_id=turn.state.current_session_id, task_id=task.task_id).info(
                '[纠错核验] event={} issue={} skill={} operation={} 已重新核验',
                turn.event_id, issue, task.skill, operation(task))
