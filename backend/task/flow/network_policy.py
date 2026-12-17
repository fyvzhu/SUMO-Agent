"""Real-network-specific normalization and confirmation; not part of the engine."""
from .parameters import normalize_updates, parameter_model, PARAMETER_FIELDS
from .confirmation import invalidate_confirmation


class NetworkPolicy:
    def validate_updates(self, state, updates):
        return normalize_updates(updates)

    def apply_updates(self, state, flow, updates, processor, flows):
        updates = self.validate_updates(state, updates)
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
                updates['area_mode'] = 'place_area'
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
            if updates['area_mode'] != 'coordinate_radius':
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
            if not proposed.get('upload_id'):
                retained.pop('_upload_descriptor',None)
                task.resources.clear()
        if 'location' in updates or ('area_mode' in updates and updates['area_mode'] != task.slots.get('area_mode')):
            retained.pop('_resolved_place', None)
            retained.pop('_retry_location', None)
            retained.pop('_resolution_error', None)
        task.slots = {**retained, **proposed}
        invalidate_confirmation(task)
        task.step_id = flow.start_step().id
        if state.active_system_task and state.active_system_task.flow_id == 'system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def on_resume(self,state,flow):
        task=state.active_task
        if task.step_id in {'confirm','submit'}:
            invalidate_confirmation(task)
            task.step_id=flow.start_step().id

    def handles_turn(self, state):
        task = state.active_task
        if not task or not state.pending_turn:
            return False
        message = state.pending_turn.user_message
        value = (message.text or '').strip()
        if value in {'更换文件', '重新上传', '重新上传文件'} and task.slots.get('area_mode') in {'polygon','od_extent','taz_extent'}:
            for key in ('upload_id', 'bbox', 'zone_ids', '_upload_descriptor'):
                task.slots.pop(key, None)
            invalidate_confirmation(task)
            task.resources.clear()
            task.step_id = 'collect_upload'
            state.end_active_system_task()
            return True
        return False
