"""One durable input request per task. Only its public projection reaches the client."""

from collections import Counter
from dataclasses import dataclass
from uuid import uuid4

from backend.domain.messages import FocusedObject


@dataclass(slots=True)
class ActionResult:
    text: str = ''
    object: FocusedObject | None = None
    chart: dict | None = None
    visualization: dict | None = None
    totals: dict | None = None


def ask(task, constraint, *, role=None, items=(), kind=None, **attributes):
    task.interaction = dict(
        id=uuid4().hex,
        kind=kind or ('resource' if role else 'choice' if items else 'value'),
        text="", constraint=constraint,
        role=role,
        items=list(items),
        **attributes,
    )
    return ActionResult()


def choice_items(slot, choices):
    return [{'label': label, 'updates': {slot: value}} for value, label in choices.items()]


def resource_items(rows, slot):
    """Disambiguate same-name files without exposing internal object identifiers."""
    names = [row.get('filename') or row.get('name') or '文件' for row in rows]
    totals, seen = Counter(names), Counter()
    items = []
    for row, name in zip(rows, names):
        seen[name] += 1
        label = name if totals[name] == 1 else f'{name}（同名文件 {seen[name]}）'
        items.append(dict(label=label, updates={slot: row['id']}))
    return items


def numbered_choices(request):
    """Only the last published, ordered subset of this request is selectable."""
    return dict(enumerate(request.get('presented', ()), 1))
