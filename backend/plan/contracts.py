"""Business operations exposed to the planner, independent of upload UI and execution tools."""
from backend.skill_runtime.operation_labels import EDIT_LABELS, QUERY_LABELS, METHOD_LABELS
from backend.skill_runtime.traffic_models import allowed_roles, REQUIRED_ROLES
from backend.task.flow.demand_policy import EDIT, QUERY, FIELDS


SELECTOR = {
    'real_network_generation': 'network_type',
    'network_query': 'query_action',
    'network_edit': 'edit_operation',
    'traffic_generation': 'method',
    'traffic_query': 'traffic_query_action',
    'traffic_edit': 'traffic_edit_operation',
}

_TARGET = ('road_name', 'edge_ids', 'lane_ids')
_NETWORK = {
    'summary': (), 'validate': (), 'compare': ('other_network_id',),
    'search_roads': ('road_name', 'center_lon', 'center_lat', 'radius_m'),
    'road_details': _TARGET, 'lane_details': _TARGET,
    'connections': (*_TARGET, 'junction_id'), 'visualize': _TARGET,
    'search_junctions': ('junction_id', 'road_names', 'center_lon', 'center_lat', 'radius_m'),
    'set_speed': (*_TARGET, 'speed_kmh'), 'delete_edges': _TARGET,
    'set_lane_count': (*_TARGET, 'num_lanes', 'new_lane_turn'),
    'set_permissions': (*_TARGET, 'allow', 'disallow'),
    'set_oneway': (*_TARGET, 'keep_edge_ids'), 'set_connections': ('connections_json',),
    'crop': ('crop_edge_ids', 'crop_bbox'), 'add_edge': ('new_edge_json',),
}


def operations(flow_id):
    """List operation-specific fields, not an additional required-field validator."""
    if flow_id == 'real_network_generation':
        return {
            'simplified': ['nx', 'ny', 'road_length_m', 'lanes'],
            'real': {'area_mode': {
                'bbox': ['bbox'], 'place_area': ['location'],
                'coordinate_radius': ['center_lon', 'center_lat', 'radius_km'],
                **{role: {'file': role} for role in ('polygon', 'od_extent', 'taz_extent')},
            }},
        }
    if flow_id == 'traffic_generation':
        return {
            key: dict(label=label, files=REQUIRED_ROLES[key],
                      optional_files=sorted(allowed_roles(key) - set(REQUIRED_ROLES[key])),
                      inputs={
                          'random': 'traffic_level | vehicle_count | rate_vph',
                          'od_pair': 'edge_od 文件或 origin + destination + (vehicle_count | rate_vph)，可选 via_edge_ids',
                          'detector': '检测器编号计数需 detectors 映射，道路编号计数不需要',
                      }.get(key, '根据文件内容解析'))
            for key, label in METHOD_LABELS.items()
        }
    labels = {'traffic_edit': EDIT, 'traffic_query': QUERY,
              'network_edit': EDIT_LABELS, 'network_query': QUERY_LABELS}.get(flow_id, {})
    fields = FIELDS if flow_id.startswith('traffic_') else _NETWORK
    return {key: dict(label=label, fields=fields[key]) for key, label in labels.items()}
