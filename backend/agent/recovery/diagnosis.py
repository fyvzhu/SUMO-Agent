"""Classify a rejected action from structured evidence, without replaying it."""
import re
from pydantic import ValidationError

ACTIONS = {
    'bind_resource': 'inspect_resource', 'choose_option': 'clarify_user',
    'update_task': 'repair_parameters', 'select_task': 'reselect_operation',
    'submit_task': 'stop', 'cancel_job': 'stop', 'cancel_task': 'stop',
}


def diagnose(name, error):
    issue = dict(getattr(error, 'issue', {}))
    if isinstance(error, ValidationError):
        details = error.errors(include_input=False, include_url=False)
        issue.update(issue='invalid_parameters',
                     affected_fields=sorted({str(e['loc'][0]) for e in details if e['loc']}))
    code = issue.get('issue') or (str(error).splitlines()[0][:100] if str(error) else '')
    if not re.fullmatch('[a-z_]{1,100}', code):
        code = type(error).__name__
    action = issue.get('recommended_action', ACTIONS.get(name, 'repair_parameters'))
    return dict(issue, issue=code, recommended_action=action)
