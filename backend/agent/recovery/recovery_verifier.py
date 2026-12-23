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
        elif issue == 'invalid_parameters':
            fixed = bool(fields) and fields <= task.slots.keys() and not fields.intersection(missing)
        elif item['tool'] == 'bind_resource':
            fixed = not requirements.get('role') and any(
                (task.task_id, role) in turn.workspace.bound for role in task.resources)
        else:
            continue
        if fixed:
            item['outcome'] = 'resolved'
            logger.bind(session_id=turn.state.current_session_id, task_id=task.task_id).info(
                '[纠错核验] event={} issue={} skill={} operation={} 已重新核验',
                turn.event_id, issue, task.skill, operation(task))
