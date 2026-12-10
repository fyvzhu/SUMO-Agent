"""Real-network-specific normalization and confirmation; not part of the engine."""
from backend.task.flow.parameters import (normalize_updates, parameter_model, PARAMETER_FIELDS,
    explicit_confirmation, awaiting_confirmation)


def invalidate_confirmation(task):
    task.summary_fingerprint = task.summary_message_id = task.summary_turn_id = None
    task.confirmed_fingerprint = task.action_request_id = None
    task.slots.pop('user_confirmation', None)


class NetworkPolicy:
    def validate_updates(self, state, updates):
        return normalize_updates(updates)

    def apply_updates(self, state, flow, updates, processor, flows):
        updates = self.validate_updates(state, updates)
        confirmation = updates.pop('user_confirmation', None)
        if confirmation is False:
            processor.handle_cancel_flow(state, flows)
            return
        # Only explicit next-turn confirmation authorizes execution, never model true.
        if not updates:
            return
        task = state.active_task
        if 'area_mode' not in updates:
            if 'bbox' in updates:
                updates['area_mode'] = 'bbox'
            elif 'center_lon' in updates or 'center_lat' in updates:
                updates['area_mode'] = 'coordinate_radius'
            elif 'location' in updates:
                updates['area_mode'] = 'place_radius'
        proposed = {key: value for key, value in task.slots.items() if key in PARAMETER_FIELDS}
        if 'area_mode' in updates and updates['area_mode'] != proposed.get('area_mode'):
            for key in ('location', 'bbox', 'center_lon', 'center_lat'):
                proposed.pop(key, None)
            if updates['area_mode'] == 'bbox':
                proposed.pop('radius_km', None)
        proposed.update(updates)
        task.slots = parameter_model(proposed).model_dump(mode='json', exclude_none=True)
        invalidate_confirmation(task)
        task.step_id = flow.start_step().id
        if state.active_system_task and state.active_system_task.flow_id == 'system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def handles_turn(self, state):
        task = state.active_task
        if not task or not state.pending_turn:
            return False
        message = state.pending_turn.user_message
        retry = task.step_id == 'submit' and task.action_request_id == message.message_id
        return retry or (awaiting_confirmation(state) and explicit_confirmation(message.text) is not None)
