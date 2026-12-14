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
        if 'network_type' in updates and updates['network_type'] not in {'real', 'simplified'}:
            raise ValueError('请选择真实或简化路网')
        if 'area_mode' not in updates:
            if 'bbox' in updates:
                updates['area_mode'] = 'bbox'
            elif 'center_lon' in updates or 'center_lat' in updates:
                updates['area_mode'] = 'coordinate_radius'
            elif 'location' in updates:
                updates['area_mode'] = ('place_radius' if 'radius_km' in updates or task.slots.get('area_mode') == 'place_radius' else 'place_area')
        if 'network_type' not in updates:
            if set(updates) & {'nx', 'ny', 'road_length_m', 'lanes'}:
                updates['network_type'] = 'simplified'
            elif set(updates) & {'area_mode', 'bbox', 'location', 'center_lon', 'center_lat'}:
                updates['network_type'] = 'real'
        proposed = {key: value for key, value in task.slots.items() if key in PARAMETER_FIELDS}
        if 'network_type' in updates and updates['network_type'] != proposed.get('network_type', 'real'):
            proposed = {key: value for key, value in proposed.items() if key == 'output_dir'}
        if 'area_mode' in updates and updates['area_mode'] != proposed.get('area_mode'):
            for key in ('location', 'bbox', 'center_lon', 'center_lat', 'upload_id', 'zone_ids'):
                proposed.pop(key, None)
            if updates['area_mode'] not in {'place_radius', 'coordinate_radius'}:
                proposed.pop('radius_km', None)
        proposed.update(updates)
        if 'location' in updates and proposed.get('area_mode') == 'place_area':
            proposed.pop('bbox', None)
        descriptor = task.slots.get('_upload_descriptor')
        if descriptor and proposed.get('area_mode') in descriptor.get('available_modes', []):
            proposed.update(upload_id=descriptor['id'], bbox=descriptor['bbox'])
        parameter_model(proposed)
        retained = {key: value for key, value in task.slots.items() if key.startswith('_')}
        if (('network_type' in updates and updates['network_type'] != task.slots.get('network_type'))
                or ('area_mode' in updates and updates['area_mode'] != task.slots.get('area_mode'))):
            retained['_upload_revision'] = task.slots.get('_upload_revision', 0) + 1
        if 'location' in updates or ('area_mode' in updates and updates['area_mode'] != task.slots.get('area_mode')):
            retained.pop('_resolved_place', None)
        task.slots = {**retained, **proposed}
        invalidate_confirmation(task)
        task.step_id = flow.start_step().id
        if state.active_system_task and state.active_system_task.flow_id == 'system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def on_resume(self,state,flow):
        task=state.active_task
        if task.step_id in {'summary','confirm','submit'}:
            invalidate_confirmation(task)
            task.step_id='prepare_summary'

    def handles_turn(self, state):
        task = state.active_task
        if not task or not state.pending_turn:
            return False
        message = state.pending_turn.user_message
        value = (message.text or '').strip()
        if value in {'更换文件', '重新上传', '重新上传文件'} and task.slots.get('area_mode') in {'polygon','od_extent','taz_extent'}:
            for key in ('upload_id', 'bbox', 'zone_ids', '_upload_descriptor'):
                task.slots.pop(key, None)
            task.slots['_upload_revision'] = task.slots.get('_upload_revision', 0) + 1
            invalidate_confirmation(task)
            task.step_id = 'collect_upload'
            state.end_active_system_task()
            return True
        choices = ({'1': 'real', '2': 'simplified'} if task.step_id == 'choose_type' else
                   {'1': 'bbox', '2': 'place_area', '3': 'coordinate_radius', '4': 'polygon',
                    '5': 'od_extent', '6': 'taz_extent'} if task.step_id == 'mode' else {})
        if value in choices:
            task.slots['_menu_update'] = {'network_type' if task.step_id == 'choose_type' else 'area_mode': choices[value]}
            return True
        retry = task.step_id == 'submit' and task.action_request_id == message.message_id
        return retry or (awaiting_confirmation(state) and explicit_confirmation(message.text) is not None)
