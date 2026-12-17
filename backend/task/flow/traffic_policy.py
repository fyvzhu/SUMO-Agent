"""Traffic collection, mergeable resource roles and explicit confirmation."""

import json
import re
from pydantic import TypeAdapter
from backend.skill_runtime.traffic_models import TrafficRequest
from .confirmation import invalidate_confirmation


def od_quantity(text):
    """Only interpret a standalone quantity while waiting for OD demand."""
    count = re.fullmatch(r'([0-9]{1,9})\s*辆?', text)
    if count and int(count[1]) > 0:
        return {'vehicle_count': int(count[1])}
    rate = re.fullmatch(r'每小时\s*([0-9]{1,9}(?:\.[0-9]+)?)\s*辆?', text)
    if not rate:
        rate = re.fullmatch(r'([0-9]{1,9}(?:\.[0-9]+)?)\s*辆\s*/\s*小时', text)
    if rate and float(rate[1]) > 0:
        return {'rate_vph': float(rate[1])}
    return None


def explicit_resource_bindings(text):
    """Structured resource references are data, not strings the LLM must recopy.

    Interpret neither commands nor intent here. Only use explicitly supplied,
    typed resource fields once the planner has selected this business Flow.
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


class TrafficPolicy:
    def validate_updates(self, state, updates):
        fields = set(TrafficRequest.model_fields) | {
            'network_reference',
            'selection_index',
            'upload_role',
        }
        if set(updates) - fields:
            raise ValueError('未知车流参数')
        result = {}
        for key, value in updates.items():
            if key == 'selection_index':
                annotation = int
            elif key in {'network_reference', 'upload_role'}:
                annotation = str
            else:
                annotation = TrafficRequest.model_fields[key].annotation
            result[key] = TypeAdapter(annotation).validate_python(value, strict=True)
        if 'upload_role' in result:
            from backend.skill_runtime.traffic_models import ROLES

            if result['upload_role'] not in ROLES | {'source_network'}:
                raise ValueError('未知上传文件角色')
        return result

    def apply_updates(self, state, flow, updates, processor, flows):
        if state.pending_turn and state.pending_turn.user_message.text:
            binding = explicit_resource_bindings(state.pending_turn.user_message.text)
            if 'network_id' in binding:
                updates.pop('network_reference', None)
            updates = {**updates, **binding}
        updates = self.validate_updates(state, updates)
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
            # A level is meaningful only in random mode. Do not turn a previous
            # Poisson expectation into an exact OD count on a mode switch.
            if s.get('method') == 'random':
                s.pop('vehicle_count', None)
            s.pop('traffic_level', None)
            updates.pop('traffic_level', None)
        if method in {'random', 'od_pair'}:
            s.pop('arrival_process', None)
            updates.pop('arrival_process', None)
        if method != s.get('method'):
            s.pop('upload_role', None)
            if method != 'od_pair':
                for key in ('origin', 'destination', 'via_edge_ids'):
                    s.pop(key, None)
            if method not in {'random', 'od_pair'}:
                for key in ('vehicle_count', 'rate_vph', 'traffic_level', 'arrival_process'):
                    s.pop(key, None)
            if method != 'detector':
                s.pop('engine', None)
        reference = updates.get('network_reference') or updates.get('network_id')
        if reference and reference != s.get('network_id') and reference not in s.get('_network_aliases', []):
            if s.get('network_id'):
                for key in ('origin', 'destination', 'via_edge_ids'):
                    s.pop(key, None)
                if s.get('inputs', {}).get('zones', '').startswith('admin_'):
                    s['inputs'].pop('zones')
                for role in ('edge_od', 'route_pool', 'detectors', 'counts', 'turns', 'inflows'):
                    s.get('inputs', {}).pop(role, None)
                    task.resources.pop(role, None)
            for key in ('network_id', 'network_reference', '_network_aliases'):
                s.pop(key, None)
            task.resources.pop('source_network', None)
        for key in ('traffic_level', 'vehicle_count', 'rate_vph'):
            if key not in updates and updates.keys() & {'traffic_level', 'vehicle_count', 'rate_vph'}:
                s.pop(key, None)
        if s.get('upload_role') == 'source_network' and 'network_id' in updates:
            s.pop('upload_role', None)
        if s.get('upload_role') in updates.get('inputs', {}):
            s.pop('upload_role', None)
        inputs = {**s.pop('inputs', {}), **updates.pop('inputs', {})}
        for role in inputs.keys() - allowed:
            task.resources.pop(role, None)
            inputs.pop(role)
        if inputs:
            s['inputs'] = inputs
        s.update(updates)
        invalidate_confirmation(task)
        task.step_id = 'prepare'
        if state.active_system_task and state.active_system_task.flow_id == 'system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def on_resume(self, state, flow):
        invalidate_confirmation(state.active_task)
        state.active_task.step_id = 'prepare'
