"""Shared names used in conversation summaries and execution diagnostics."""
from backend.skill_runtime.traffic_models import METHOD_LABELS, ROLE_LABELS

AREA_LABELS = {
    'bbox': '边界框 bbox', 'place_area': '按地名范围生成', 'coordinate_radius': '中心坐标＋半径',
    'polygon': '多边形范围', 'od_extent': 'OD 需求范围', 'taz_extent': '交通分区范围',
}

EDIT_LABELS = {'set_speed':'修改道路限速','delete_edges':'删除道路','set_lane_count':'修改车道数',
    'set_permissions':'修改通行权限','set_oneway':'双向改为单向','set_connections':'修改车道连接',
    'crop':'裁剪路网','add_edge':'增加道路'}
QUERY_LABELS={'summary':'路网整体概况','search_roads':'查找道路','road_details':'道路详情与限速',
    'search_junctions':'查询路口','lane_details':'查询车道','connections':'查询连接','compare':'对比路网版本','validate':'检查路网','visualize':'查看路网图'}


def job_label(parameters):
    kind = parameters.get('network_type', 'real')
    if kind == 'experiment':
        return '信号控制策略对比'
    if kind == 'edited':
        return EDIT_LABELS.get(parameters.get('operation'), '路网修改')
    if kind == 'traffic':
        if parameters.get('method')=='edit':
            return '车流修改'
        return METHOD_LABELS.get(parameters.get('method'), '车流生成')
    return '简化路网生成' if kind == 'simplified' else '真实路网下载'


# These are display names only. Leave the planning schema and prompts unchanged.
_FIELDS = {
    **ROLE_LABELS,
    'stops':'公交站点', 'strategies':'对比策略','primary':'主指标','baseline':'基准策略',
    'seeds':'随机种子','simulation_action':'仿真操作','display_mode':'显示模式',
    'source_demand':'源车流', 'demand_id':'车流编号', 'vehicle_mix':'车型比例',
    'traffic_query_action':'车流查询内容', 'traffic_edit_operation':'车流修改方式',
    'network_type':'路网类型', 'nx':'横向路口数', 'ny':'纵向路口数', 'road_length_m':'路口间距',
    'lanes':'每方向车道数', 'output_dir':'输出目录', 'upload_id':'上传文件',
    'network_id':'路网编号', 'query_action':'查询内容', 'edit_operation':'修改方式', 'road_name':'道路名称',
    'edge_ids':'道路编号', 'lane_ids':'车道编号', 'junction_id':'路口编号', 'road_names':'道路名称',
    'other_network_id':'对比路网', 'radius_m':'半径', 'speed_kmh':'限速', 'num_lanes':'新车道数',
    'allow':'允许车型', 'disallow':'禁止车型', 'keep_edge_ids':'保留方向', 'crop_edge_ids':'保留道路',
    'crop_bbox':'裁剪范围', 'connections_json':'车道连接', 'new_edge_json':'新增道路',
    'reference_location':'参考位置', 'scope_all':'应用范围', 'limit':'返回数量',
    'offset':'查询起始位置', 'method':'生成方式', 'traffic_level':'车流程度', 'begin':'起始时间',
    'end':'结束时间', 'vehicle_count':'车辆总数', 'rate_vph':'发车率', 'arrival_process':'发车方式',
    'vehicle_class':'车型', 'seed':'随机种子', 'origin':'起点', 'destination':'终点', 'via_edge_ids':'途经道路',
    'inputs':'输入文件', 'crs':'坐标系', 'time_origin':'时间基准', 'engine':'分配工具',
    'max_snap_distance_m':'最大匹配距离', 'gps_fill_gaps_m':'轨迹补全距离', 'scale':'缩放比例',
    'source_network':'源路网', 'network':'路网', 'edge_ids_or_lane_ids':'道路或车道编号',
    'allow_or_disallow':'允许或禁止的车型', 'bbox_or_crop_edge_ids':'裁剪范围或保留道路',
    'connections':'车道连接', 'new_edge':'新增道路参数', 'polygon':'范围多边形',
    'od_extent':'OD 范围', 'taz_extent':'交通分区范围',
}


def field_name(key):
    return _FIELDS.get(key, key)
