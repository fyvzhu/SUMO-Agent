"""Task-local collection and server confirmation for query/edit tasks."""

from .update_policy import PreparedPolicy
from .source_selection import reset_changed_network


class OperationsPolicy(PreparedPolicy):
    def validate_updates(self, spec, updates):
        if updates.get('view', 'map') != 'map':
            raise ValueError('Unknown network view')
        if set(updates).difference(spec.input_slots):
            raise ValueError('Unknown network operation parameter')
        from backend.skill_runtime.query_models import QueryRequest
        from pydantic import TypeAdapter

        annotations = {
            **QueryRequest.__annotations__,
            'speed_kmh': float,
            'num_lanes': int,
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

    def apply_updates(self, state, spec, updates):
        updates = self.validate_updates(spec, updates)
        if not updates:
            return
        task = state.active_task
        role = updates.get('upload_role')
        if role and role not in spec.resources:
            raise ValueError('此任务不支持上传该文件')
        if role == 'comparison_network':
            updates['query_action'] = 'compare'
        if 'other_network_id' in updates and task.slots.get('upload_role') == 'comparison_network':
            task.slots.pop('upload_role')
        old = task.slots.get(spec.selector)
        new = updates.get(spec.selector)
        if new and old and new != old:
            from backend.skill_runtime.operations import operations
            methods = operations(task.kind)
            for key in set(methods[old]['fields']) - set(methods[new]['fields']):
                task.slots.pop(key, None)
                task.constraints.pop(key, None)
            if old == 'compare':
                task.resources.pop('comparison_network', None)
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
        if task.kind == 'network_edit':
            if updates.get('lane_ids') and updates.get('edge_ids'):
                raise ValueError('conflicting_target_scope: lane_ids / edge_ids')
            for target in ('lane_ids','edge_ids','road_name'):
                if updates.get(target):
                    for other in {'lane_ids','edge_ids','road_name'} - {target} - updates.keys():
                        task.slots.pop(other, None)
            for key, opposite in [('allow','disallow'),('disallow','allow')]:
                if key in updates:
                    task.slots.pop(opposite, None)
                    if 'permission_mode' not in updates:
                        task.slots.pop('permission_mode', None)
        # Changing a name/source discards resolved choices, never retain stale Edge IDs.
        source_changed = reset_changed_network(task, updates)
        target_changed = any(
            key in updates and updates[key] != task.slots.get(key)
            for key in ('road_name', 'reference_location', 'center_lon', 'center_lat', 'radius_m')
        )
        if source_changed or target_changed:
            keys = ('edge_ids', 'lane_ids')
            if source_changed:
                keys += ('keep_edge_ids', 'crop_edge_ids', 'connections_json', 'new_edge_json', 'junction_id')
            for key in keys:
                if key not in updates:
                    task.slots.pop(key, None)
            if 'scope_all' not in updates:
                task.slots.pop('scope_all', None)
        if source_changed:
            task.constraints.clear()
            task.slots.pop('new_lane_turn', None)
        self.commit_updates(state, updates)
