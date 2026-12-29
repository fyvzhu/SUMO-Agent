"""Bounded repairs within the same Deep Agents run. No tool replay on writes."""
from backend.infrastructure.logging import logger
from backend.agent.context_builder import operation
from .diagnosis import diagnose
from .progress import ProgressTracker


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

    @staticmethod
    def record(turn, name, report, stage):
        task = turn.state.active_task
        if not task:
            return
        code = report.get('issue') or report['verdict']
        entry = dict(tool=name, issue=code, action=report['recommended_action'], stage=stage,
                     skill=task.skill, operation=operation(task), fields=report.get('affected_fields', []),
                     outcome='pending', event=turn.event_id)
        if report.get('category'):
            entry.update(category=report['category'], detail_code=report['detail_code'])
            logger.bind(session_id=turn.state.current_session_id, task_id=task.task_id).info(
                '[校验] event={} stage={} category={} reason={} fields={}', turn.event_id,
                stage, entry['category'], entry['detail_code'], entry['fields'])
            if task.recovery_history and task.recovery_history[-1] == entry:
                return
        task.recovery_history = (task.recovery_history + [entry])[-8:]

    def reject(self, turn, name, error):
        issue = diagnose(name, error)
        code, action = issue['issue'], issue['recommended_action']
        stuck = self.progress.failed(name, code)
        if name in ('submit_task','cancel_job','cancel_task') or turn.committed:
            action = 'stop'
        elif not turn.state.active_task and code == 'unchanged_tool_and_inputs' and len(self.progress.failures) >= 2:
            action = 'stop'
        elif stuck or action == 'replan':
            if self.MAX_REPLANS == 0:
                action = 'retry_tool'
            elif self.replans >= self.MAX_REPLANS:
                action = 'stop'
            else:
                action = 'replan'
                self.replans += 1
                self.progress.failures.clear()
        self.stopped = action == 'stop'
        self.feedback = dict(issue, rejected=name, issue=code, recommended_action=action,
                             remaining=max(0,self.MAX_CALLS-self.calls), stop_tools=self.exhausted)
        self.record(turn, name, self.feedback, 'tool')
        task = turn.state.active_task
        if task and action == 'replan':
            task.plan = [item for item in task.plan if item.get('status') == 'completed']
        logger.bind(session_id=turn.state.current_session_id).info(
            '[纠错] event={} tool={} action={} attempts={} replans={} stopped={}',
            turn.event_id, name, action, self.calls, self.replans, self.exhausted)
