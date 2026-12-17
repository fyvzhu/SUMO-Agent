"""Merge only the current operation's inputs; every change invalidates confirmation."""
from pydantic import TypeAdapter
from backend.skill_runtime.demand_models import DemandEdit, DemandQuery, VehicleShare
from .confirmation import invalidate_confirmation

QUERY = {
    'summary': '车流基本信息（车辆总数、车型种类、发车时间范围、起终点数量）',
    'vehicle_types': '车型分布（数量及占比）',
    'time_distribution': '时间分布（各时间段计划发车数量）',
    'od_distribution': 'OD 分布（起终点之间的交通需求）',
    'edge_usage': '道路车流（规划经过指定道路的车辆数量）',
    'vehicle_route': '车辆路径（指定车辆的完整规划路线）',
    'turn_ratio': '路口转向比例（进口各方向的计划通行次数及占比）',
}
EDIT = {
    'add_vehicles': '增加车辆', 'append_od': '追加指定 OD 车流',
    'scale_global': '整体车流缩放', 'scale_local': '局部车流缩放',
    'redistribute_vehicle_mix': '重新分配车型比例', 'reroute': '修改车辆路线（绕行）',
}
FIELDS = {
    'summary': (), 'vehicle_types': (), 'od_distribution': (),
    'time_distribution': ('interval',), 'edge_usage': ('road_name',),
    'vehicle_route': ('vehicle_id',), 'turn_ratio': ('junction_id','approach'),
    'add_vehicles': ('vehicle_count','vehicle_class'),
    'append_od': ('origin','destination','vehicle_count','begin','end','vehicle_class'),
    'scale_global': ('factor',), 'scale_local': ('road_name','factor'),
    'redistribute_vehicle_mix': ('vehicle_mix',), 'reroute': ('road_name','percentage'),
}
TYPES = {
    'vehicle_count': int, 'selection_index': int, 'interval': float, 'begin': float, 'end': float,
    'factor': float, 'percentage': float, 'vehicle_mix': list[VehicleShare],
    'traffic_query_action': DemandQuery.model_fields['operation'].annotation,
    'traffic_edit_operation': DemandEdit.model_fields['operation'].annotation,
}


class DemandPolicy:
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
        # A concrete OD or departure window must never be lost to a broader "add" label.
        if action == 'traffic_edit_operation':
            operation = updates.get(action, slots.get(action))
            if operation == 'add_vehicles' and {'origin','destination','begin','end'} & updates.keys():
                updates[action] = 'append_od'
                if slots.get(action) == 'add_vehicles':
                    for key in FIELDS['add_vehicles']:
                        if key in slots:
                            updates.setdefault(key, slots[key])
            if operation == 'scale_global' and 'road_name' in updates:
                updates[action] = 'scale_local'
        if action in updates and slots.get(action) and updates[action] != slots[action]:
            for key in FIELDS[slots[action]]:
                slots.pop(key, None)
        focus = state.focused_object
        # A pronoun or a repeated focus title means the selected resource, never a filename search.
        for kind, label in (('network','路网'), ('demand','车流')):
            name = kind+'_reference'
            reference = updates.get(name)
            if not reference:
                continue
            if reference in {p+label for p in ('当前','这份','本次','该','这个','当前的','现有')}:
                updates.pop(name)
            elif focus and reference == focus.title and (
                focus.type == kind or kind == 'demand' and focus.attributes.get('role') == 'source_demand'
            ):
                updates.pop(name)
                updates.setdefault(kind+'_id', focus.id)
        for kind in ('network','demand'):
            key, ref, role = kind+'_id', kind+'_reference', 'source_'+kind
            if key in updates or ref in updates:
                if kind == 'network':
                    slots.pop('_paired_network', None)
                slots.pop(ref, None)
                slots.pop(key, None)
                if slots.get('upload_role') == role or {'source_network','source_demand'} <= task.resources.keys():
                    slots.pop('upload_role', None)
                task.resources.pop(role, None)
                if key in updates:
                    updates.pop(ref, None)
        slots.update(updates)
        self.on_resume(state, flow)

    def on_resume(self, state, flow):
        invalidate_confirmation(state.active_task)
        state.active_task.step_id = 'prepare'

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)
