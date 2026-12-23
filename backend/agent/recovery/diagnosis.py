"""Classify a rejected action from structured evidence, without replaying it."""
import re
from backend.domain.validation import validation_issue

ACTIONS = {
    'bind_resource': 'inspect_resource', 'choose_option': 'clarify_user',
    'update_task': 'repair_parameters', 'select_task': 'reselect_operation',
    'submit_task': 'stop', 'cancel_job': 'stop', 'cancel_task': 'stop',
}


def diagnose(name, error):
    issue = validation_issue(error) or {}
    code = issue.get('issue') or (str(error).splitlines()[0][:100] if str(error) else '')
    if not re.fullmatch('[a-z_]{1,100}', code):
        code = type(error).__name__
    action = issue.get('recommended_action', ACTIONS.get(name, 'repair_parameters'))
    return dict(issue, issue=code, recommended_action=action)
