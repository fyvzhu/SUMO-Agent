"""Task-local collection and server confirmation for query/edit flows."""

from backend.task.flow.confirmation import invalidate_confirmation

FIELDS = {
    'upload_role',
    'network_id',
    'network_reference',
    'network_name',
    'query_action',
    'edit_operation',
    'road_name',
    'edge_ids',
    'lane_ids',
    'center_lon',
    'center_lat',
    'radius_m',
    'junction_id',
    'road_names',
    'other_network_id',
    'speed_kmh',
    'num_lanes',
    'new_lane_turn',
    'allow',
    'disallow',
    'keep_edge_ids',
    'crop_edge_ids',
    'crop_bbox',
    'connections_json',
    'new_edge_json',
    'selection_index',
    'reference_location',
    'scope_all',
    'limit',
    'offset',
    'output_dir',
}


class OperationsPolicy:
    def validate_updates(self, state, updates):
        if set(updates) - FIELDS:
            raise ValueError('Unknown network operation parameter')
        from backend.skill_runtime.query_models import QueryRequest
        from pydantic import TypeAdapter

        annotations = {
            **QueryRequest.__annotations__,
            'speed_kmh': float,
            'num_lanes': int,
            'selection_index': int,
            'scope_all': bool,
            'allow': list[str],
            'disallow': list[str],
            'keep_edge_ids': list[str],
            'crop_edge_ids': list[str],
            'crop_bbox': list[float],
        }
        result = {}
        for key, value in updates.items():
            if key in annotations:
                result[key] = TypeAdapter(annotations[key]).validate_python(value, strict=True)
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f'{key} must be nonempty text')
            else:
                result[key] = value.strip()
        return result

    def apply_updates(self, state, flow, updates, processor, flows):
        updates = self.validate_updates(state, updates)
        if not updates:
            return
        task = state.active_task
        role = updates.get('upload_role')
        if role and role not in flow.resources:
            raise ValueError('此任务不支持上传该文件')
        if role == 'comparison_network':
            updates['query_action'] = 'compare'
        if (
            'network_id' in updates
            and task.slots.get('upload_role') == 'source_network'
            or 'other_network_id' in updates
            and task.slots.get('upload_role') == 'comparison_network'
        ):
            task.slots.pop('upload_role', None)
        import json

        for key in ('new_edge_json', 'connections_json'):
            if key in updates and task.slots.get(key):
                try:
                    prior = json.loads(task.slots[key])
                    new = json.loads(updates[key])
                    if isinstance(prior, dict) and isinstance(new, dict):
                        updates[key] = json.dumps({**prior, **new}, ensure_ascii=False)
                    elif (
                        isinstance(prior, list)
                        and isinstance(new, list)
                        and len(prior) == len(new)
                        and all(isinstance(v, dict) for v in prior + new)
                    ):
                        updates[key] = json.dumps(
                            [{**a, **b} for a, b in zip(prior, new)], ensure_ascii=False
                        )
                except (ValueError, TypeError):
                    pass
        # Changing a name/source discards resolved choices, never retain stale Edge IDs.
        previous_source = (
            task.slots.get('network_reference')
            or task.slots.get('network_id')
            or task.slots.get('network_name')
        )
        aliases = set(task.slots.get('_network_aliases', []))
        if previous_source:
            aliases.add(previous_source)
        source_changed = bool(
            previous_source
            and any(
                key in updates and updates[key] not in aliases
                for key in ('network_id', 'network_reference', 'network_name')
            )
        )
        target_changed = any(
            key in updates and updates[key] != task.slots.get(key)
            for key in ('road_name', 'reference_location', 'center_lon', 'center_lat', 'radius_m')
        )
        if source_changed:
            task.resources.pop('source_network', None)
            for key in ('network_id', 'network_name', 'network_reference', '_network_aliases'):
                task.slots.pop(key, None)
        if source_changed or target_changed:
            keys = ('edge_ids', 'lane_ids', 'selection_index', '_chosen_ids')
            if source_changed:
                keys += ('keep_edge_ids', 'crop_edge_ids', 'connections_json', 'new_edge_json', 'junction_id')
            for key in keys:
                if key not in updates:
                    task.slots.pop(key, None)
            if 'scope_all' not in updates:
                task.slots.pop('scope_all', None)
        if source_changed or 'edit_operation' in updates and updates['edit_operation'] != task.slots.get('edit_operation'):
            task.slots.pop('new_lane_turn',None)
        task.slots.update(updates)
        invalidate_confirmation(task)
        task.step_id = 'prepare'
        if state.active_system_task and state.active_system_task.flow_id == 'system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def on_resume(self, state, flow):
        invalidate_confirmation(state.active_task)
        state.active_task.step_id = 'prepare'
