"""Merge only the current operation's inputs; every change invalidates confirmation."""
from pydantic import TypeAdapter
from backend.skill_runtime.demand_models import ADJUST_FIELDS, DemandEdit, DemandQuery, VehicleShare
from .policies import PreparedPolicy

QUERY = {
    'vehicle_total': '车辆总数',
    'vehicle_types': '车型分布（车辆类别、车型编号、数量及占比）',
    'time_distribution': '时间分布（各时间段计划发车数量）',
    'od_distribution': 'OD 分布（起终点数量、组合及车辆数）',
    'edge_usage': '道路车流（规划经过指定道路的车辆数量）',
    'vehicle_route': '车辆路径（指定车辆的完整规划路线）',
    'turn_ratio': '路口转向比例（进口各方向的计划通行次数及占比）',
}
EDIT = {
    'adjust_vehicles': '增减车辆', 'adjust_od': '增减指定 OD 车流（Edge ID）',
    'scale_global': '整体车流缩放', 'scale_local': '局部车流缩放',
    'redistribute_vehicle_mix': '重新分配车型比例', 'reroute': '修改车辆路线（绕行）',
}
FIELDS = {
    'vehicle_total': (), 'vehicle_types': (), 'od_distribution': (),
    'time_distribution': ('interval',), 'edge_usage': ('road_name',),
    'vehicle_route': ('vehicle_id',), 'turn_ratio': ('junction_id','approach'),
    'adjust_vehicles': (*ADJUST_FIELDS['adjust_vehicles'], 'vehicle_class'),
    'adjust_od': ADJUST_FIELDS['adjust_od'],
    'scale_global': ('factor',), 'scale_local': ('road_name','factor'),
    'redistribute_vehicle_mix': ('vehicle_mix',), 'reroute': ('road_name','percentage'),
}
TYPES = {
    'direction': DemandEdit.model_fields['direction'].annotation,
    'vehicle_count': int, 'selection_index': int, 'interval': float, 'begin': float, 'end': float,
    'factor': float, 'percentage': float, 'vehicle_mix': list[VehicleShare],
    'traffic_query_action': DemandQuery.model_fields['operation'].annotation,
    'traffic_edit_operation': DemandEdit.model_fields['operation'].annotation,
}


class DemandPolicy(PreparedPolicy):
    def validate_updates(self, state, updates):
        result = {}
        for key, value in updates.items():
            adapter = TypeAdapter(TYPES.get(key, str))
            val = adapter.validate_python(value, strict=True)
            if isinstance(val, str):
                val = val.strip()
                if not val:
                    raise ValueError('请提供非空的车流参数。')
            result[key] = adapter.dump_python(val, mode='json')
        if result.get('upload_role') not in (None, 'source_network', 'source_demand'):
            raise ValueError('请选择路网或车流文件。')
        return result

    def apply_updates(self, state, flow, updates, processor, flows):
        task = state.active_task
        slots = task.slots
        action = 'traffic_query_action' if flow.id == 'traffic_query' else 'traffic_edit_operation'
        if action == 'traffic_edit_operation':
            operation = updates.get(action, slots.get(action))
            if operation == 'adjust_vehicles' and {'origin','destination','begin','end'} & updates.keys():
                updates[action] = 'adjust_od'
            if slots.get(action) == 'adjust_vehicles' and updates.get(action) == 'adjust_od':
                for key in FIELDS['adjust_vehicles']:
                    if key in slots:
                        updates.setdefault(key, slots[key])
            if updates.get('direction') == 'increase' and slots.get('vehicle_class') == 'all':
                slots.pop('vehicle_class')
            if operation == 'scale_global' and 'road_name' in updates:
                updates[action] = 'scale_local'
        if action in updates and slots.get(action) and updates[action] != slots[action]:
            for key in FIELDS[slots[action]]:
                slots.pop(key, None)
        if action == 'traffic_edit_operation' and updates.get(action) not in (None, 'scale_local', 'scale_global'):
            slots.pop('factor', None)
        for kind in ('network','demand'):
            key, ref, role = kind+'_id', kind+'_reference', 'source_'+kind
            if key in updates or ref in updates:
                if kind == 'network':
                    slots.pop('_paired_network', None)
                elif slots.get('_paired_network') and slots.get('network_id') == slots['_paired_network']:
                    # A derived NET belongs only to the ROU which supplied it.
                    slots.pop('_paired_network')
                    slots.pop('network_id')
                    task.resources.pop('source_network', None)
                slots.pop(ref, None)
                slots.pop(key, None)
                if slots.get('upload_role') == role or {'source_network','source_demand'} <= task.resources.keys():
                    slots.pop('upload_role', None)
                task.resources.pop(role, None)
                if key in updates:
                    updates.pop(ref, None)
        self.commit_updates(state, updates)
