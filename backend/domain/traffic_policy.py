"""Traffic collection, mergeable resource roles and explicit confirmation."""

import json
from pydantic import TypeAdapter
from backend.skill_runtime.traffic_models import TrafficRequest
from .update_policy import PreparedPolicy
from .source_selection import reset_changed_network


def explicit_resource_bindings(text):
    """Structured resource references are data, not strings the LLM must recopy.

    Interpret neither commands nor intent here. Only use explicitly supplied,
    typed resource fields after a task has been selected.
    """
    start = (text or '').find('{')
    if start < 0:
        return {}
    try:
        raw, _ = json.JSONDecoder().raw_decode(text[start:])
        if not isinstance(raw, dict):
            return {}
        data = {key: raw[key] for key in ('network_id', 'inputs') if key in raw}
        return TrafficRequest.model_validate(data).model_dump(include=set(data), exclude_none=True)
    except (ValueError, TypeError):
        return {}


class TrafficPolicy(PreparedPolicy):
    def validate_updates(self, updates):
        fields = set(TrafficRequest.model_fields) | {
            'network_reference',
            'upload_role',
        }
        if set(updates) - fields:
            raise ValueError('未知车流参数')
        result = {}
        for key, value in updates.items():
            if key in {'network_reference', 'upload_role'}:
                annotation = str
            else:
                annotation = TrafficRequest.model_fields[key].annotation
            result[key] = TypeAdapter(annotation).validate_python(value, strict=True)
        if 'upload_role' in result:
            from backend.skill_runtime.traffic_models import ROLES

            if result['upload_role'] not in ROLES | {'source_network'}:
                raise ValueError('未知上传文件角色')
        return result

    def apply_updates(self, state, spec, updates):
        if state.pending_turn and state.pending_turn.user_message.text and not state.pending_turn.user_message.attachments:
            binding = explicit_resource_bindings(state.pending_turn.user_message.text)
            if 'network_id' in binding:
                updates.pop('network_reference', None)
            updates = {**updates, **binding}
        updates = self.validate_updates(updates)
        updates.pop('source_sha256', None)
        task = state.active_task
        s = task.slots
        from backend.skill_runtime.traffic_models import allowed_roles

        batch = 'edge_od' in updates.get('inputs', {}) or updates.get('upload_role') == 'edge_od'
        if batch:
            updates.setdefault('method', 'od_pair')
        method = updates.get('method', s.get('method'))
        allowed = allowed_roles(method)
        if (
            set(updates.get('inputs', {})) - allowed
            or updates.get('upload_role')
            and updates['upload_role'] not in allowed | {'source_network'}
        ):
            raise ValueError('当前车流方式不接受该文件')
        if method == 'od_pair':
            single = {'origin', 'destination', 'via_edge_ids', 'vehicle_count', 'rate_vph'}
            if batch and single.intersection(updates):
                raise ValueError('请分别提供单组起终点或 Edge OD CSV。')
            if batch:
                for key in single:
                    s.pop(key, None)
            elif single.intersection(updates):
                s.get('inputs', {}).pop('edge_od', None)
                task.resources.pop('edge_od', None)
                if s.get('upload_role') == 'edge_od':
                    s.pop('upload_role', None)
            s.pop('traffic_level', None)
            updates.pop('traffic_level', None)
        if method in {'random', 'od_pair'}:
            s.pop('arrival_process', None)
            updates.pop('arrival_process', None)
        if method != s.get('method'):
            s.pop('upload_role', None)
            # A random expectation and a fixed OD count have different meanings.
            # Keep the network and common settings, never inherit file-specific units.
            from backend.skill_runtime.operations import TRAFFIC_METHOD_FIELDS
            for key in TRAFFIC_METHOD_FIELDS.get(s.get('method'), ()):
                s.pop(key, None)
        had_network = bool(s.get('network_id'))
        if reset_changed_network(task, updates) and had_network:
            for key in ('origin', 'destination', 'via_edge_ids'):
                s.pop(key, None)
            if s.get('inputs', {}).get('zones', '').startswith('admin_'):
                s['inputs'].pop('zones')
            for role in ('edge_od', 'route_pool', 'detectors', 'counts', 'turns', 'inflows'):
                s.get('inputs', {}).pop(role, None)
                task.resources.pop(role, None)
        for key in ('traffic_level', 'vehicle_count', 'rate_vph'):
            if key not in updates and updates.keys() & {'traffic_level', 'vehicle_count', 'rate_vph'}:
                s.pop(key, None)
        if s.get('upload_role') in updates.get('inputs', {}):
            s.pop('upload_role', None)
        inputs = {**s.pop('inputs', {}), **updates.pop('inputs', {})}
        for role in inputs.keys() - allowed:
            task.resources.pop(role, None)
            inputs.pop(role)
        if inputs:
            s['inputs'] = inputs
        self.commit_updates(state, updates)
