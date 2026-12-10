from backend.task.action.base import Action


class ActionRegistry:
    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}

    @property
    def names(self):
        return frozenset(self._actions)

    def register(self, action: Action) -> None:
        if action.name in self._actions:
            raise ValueError(f'Duplicate action: {action.name}')
        self._actions[action.name] = action

    def get(self, name: str) -> Action:
        if name not in self._actions:
            raise KeyError(f"Unknown action '{name}'.")
        return self._actions[name]
