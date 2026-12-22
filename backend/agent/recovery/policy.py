"""Bounded repairs within the same Deep Agents run. No tool replay on writes."""
import re
from backend.infrastructure.logging import logger
from .progress import ProgressTracker

HINTS = {
    'bind_resource': 'inspect_resource', 'choose_option': 'clarify_user',
    'update_task': 'repair_parameters', 'select_task': 'reselect_operation',
    'submit_task': 'stop', 'cancel_job': 'stop', 'cancel_task': 'stop',
}


class Recovery:
    MAX_CALLS = 24
    MAX_REPLANS = 2

    def __init__(self):
        self.progress = ProgressTracker()
        self.calls = self.replans = 0
        self.feedback = None
        self.stopped = False

    @property
    def exhausted(self):
        return self.calls >= self.MAX_CALLS or self.stopped

    def check(self, turn, name, args):
        self.calls += 1
        self.progress.begin(turn, name, args)
        self.feedback = None

    def reject(self, turn, name, error):
        issue = getattr(error, 'issue', None) or {}
        code = issue.get('issue', str(error).splitlines()[0][:100] if str(error) else type(error).__name__)
        if not re.fullmatch('[a-z_]{1,100}', code):
            code = type(error).__name__
        action = issue.get('recommended_action', HINTS.get(name, 'repair_parameters'))
        stuck = self.progress.failed(name, code)
        if name in ('submit_task','cancel_job','cancel_task') or turn.committed:
            action = 'stop'
        elif not turn.state.active_task and code == 'unchanged_tool_and_inputs' and len(self.progress.failures) >= 2:
            action = 'stop'
        elif stuck or action == 'replan':
            if self.replans >= self.MAX_REPLANS:
                action = 'stop'
            else:
                action = 'replan'
                self.replans += 1
                self.progress.failures.clear()
        self.stopped = action == 'stop'
        self.feedback = dict(issue, rejected=name, issue=code, recommended_action=action,
                             remaining=max(0,self.MAX_CALLS-self.calls), stop_tools=self.exhausted)
        task = turn.state.active_task
        if task:
            entry = dict(tool=name, issue=code, action=action, stage='tool')
            task.recovery_history = (task.recovery_history + [entry])[-8:]
            if action == 'replan':
                task.plan = [item for item in task.plan if item.get('status') == 'completed']
        logger.bind(session_id=turn.state.current_session_id).info(
            '[纠错] event={} tool={} action={} attempts={} replans={} stopped={}',
            turn.event_id, name, action, self.calls, self.replans, self.exhausted)
