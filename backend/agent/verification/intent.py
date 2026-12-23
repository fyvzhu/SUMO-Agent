"""Classify uncertainty from the live request. Invoke one reviewer only for risky drafts."""
from backend.agent.guidance import group
from backend.agent.skill_discovery import choices


def uncertainty(turn):
    task = turn.state.active_task
    if turn.recovery.exhausted or turn.recovery.feedback:
        return 'recovery'
    if not task:
        return None if turn.events or turn.object else 'unclassified'
    if turn.workspace.current_ids:
        return 'unbound_resource'
    if not task.interaction:
        return 'unchecked_goal'
    if turn.stalled:
        return 'repeated_requirement'
    if task.interaction.get('items') and group(task) in ('resource', 'operation'):
        return 'ambiguous_' + group(task)


def correction(turn, result):
    """Keep suggestions untrusted. A reviewer cannot select an option or bind a file."""
    task = turn.state.active_task
    if result.verdict == 'accept':
        return
    if result.verdict == 'missing_task' and task:
        return
    if result.verdict == 'missing_binding' and not turn.files:
        if not task or not any(rid not in turn.workspace.rejected and turn.workspace.candidates(rid)
                               for rid in turn.workspace.current_ids):
            return
    if result.verdict in ('ambiguous_intent', 'ambiguous_resource', 'wrong_skill') and not result.evidence:
        return
    report = result.model_dump()
    allowed = choices(task.skill) if task and task.skill else {}
    report['candidate_operations'] = [k for k in result.candidate_operations if k in allowed]
    turn.review_feedback = report
    if task and not turn.recovery.exhausted and result.verdict in ('wrong_skill', 'wrong_operation'):
        turn.recovery.record(turn, 'draft', report, 'intent')
    return result.verdict
