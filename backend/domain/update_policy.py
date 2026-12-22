class PreparedPolicy:
    """Source-dependent tasks always re-prepare after a change or resume."""

    def commit_updates(self, state, updates):
        from .confirmation import invalidate_confirmation
        task = state.active_task
        task.slots.update(updates)
        invalidate_confirmation(task)
        task.status = 'active'
