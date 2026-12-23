"""Business operations exposed to the planner, independent of upload UI and execution tools."""
from backend.skill_runtime.registry import NETWORK
from backend.skill_runtime.operation_labels import EDIT_LABELS, QUERY_LABELS, METHOD_LABELS
from backend.domain.demand_policy import EDIT, QUERY, FIELDS


TRAFFIC_COMMON_FIELDS = ('begin', 'end', 'vehicle_class', 'seed')
TRAFFIC_METHOD_FIELDS = {
    'random': ('traffic_level', 'vehicle_count', 'rate_vph'),
    'od_pair': ('vehicle_count', 'rate_vph', 'origin', 'destination', 'via_edge_ids'),
    'geo_od': ('crs', 'max_snap_distance_m', 'scale'),
    'taz_od': ('crs', 'scale'),
    'detector': ('engine',),
    'gps': ('crs', 'time_origin', 'gps_fill_gaps_m', 'max_snap_distance_m'),
    'turn_ratio': (),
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
    'set_permissions': (*_TARGET, 'allow', 'disallow', 'permission_mode'),
    'set_oneway': (*_TARGET, 'keep_edge_ids'), 'set_connections': ('connections_json',),
    'crop': ('crop_edge_ids', 'crop_bbox'), 'add_edge': ('new_edge_json',),
}


def operations(kind):
    """List operation-specific fields, not an additional required-field validator."""
    from .signal_models import EXPERIMENT, PREVIEW
    if kind == EXPERIMENT:
        return {'compare_signals':dict(label='信号控制策略对比',fields=('strategies','baseline','primary','seeds','begin','end'))}
    if kind == PREVIEW:
        return {'simulate':dict(label='运行 SUMO 仿真',fields=('display_mode','begin','end'))}
    if kind == NETWORK:
        return {
            'simplified': ['nx', 'ny', 'road_length_m', 'lanes'],
            'real': {'area_mode': {
                'bbox': ['bbox'], 'place_area': ['location'],
                'coordinate_radius': ['center_lon', 'center_lat', 'radius_km'],
                **{role: {'file': role} for role in ('polygon', 'od_extent', 'taz_extent')},
            }},
        }
    if kind == 'traffic_generation':
        return {key: dict(label=METHOD_LABELS[key], fields=TRAFFIC_COMMON_FIELDS + TRAFFIC_METHOD_FIELDS[key])
                for key in METHOD_LABELS}
    labels = {'traffic_edit': EDIT, 'traffic_query': QUERY,
              'network_edit': EDIT_LABELS, 'network_query': QUERY_LABELS}.get(kind, {})
    fields = FIELDS if kind.startswith('traffic_') else _NETWORK
    return {key: dict(label=label, fields=fields[key]) for key, label in labels.items()}
