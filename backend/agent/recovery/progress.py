"""Detect lack of business progress independently of generated text and tool-call IDs."""
import json
from hashlib import sha256


def digest(data):
    return sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()


def milestone(task):
    """Compare business facts across turns, ignoring generated prose and request IDs."""
    req = task.interaction
    return digest([task.skill, task.slots, task.output_mode, task.resources, task.constraints,
                   req.get('kind'), req.get('slot'), req.get('role'), req.get('questions'),
                   {k: v['revision'] for k, v in task.observations.items()}])


def revision(turn):
    task = turn.state.active_task
    return digest([turn.workspace.current_ids, turn.approved, turn.confirming, turn.ready,
                   turn.queried, [t.task_id for t in turn.state.paused_tasks],
                   [task.task_id, milestone(task)] if task else None])


class ProgressTracker:
    def __init__(self):
        self.visited = set()
        self.failures = []
        self.last = None

    def begin(self, turn, name, args):
        current = revision(turn)
        guide = name == 'read_file' and str(args.get('file_path', '')).endswith('/SKILL.md')
        signature = digest([current, name, args, None if guide else sorted(turn.read)])
        if current != self.last:
            self.failures.clear()
            self.last = current
        if signature in self.visited:
            raise ValueError('unchanged_tool_and_inputs')
        self.visited.add(signature)

    def failed(self, name, code):
        self.failures.append((name, code))
        recent = self.failures[-4:]
        return (len(recent) >= 2 and recent[-1] == recent[-2]
                or len(recent) == 4 and recent[:2] == recent[2:]
                or len(self.failures) >= 5)
