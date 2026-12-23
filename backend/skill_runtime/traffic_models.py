"""Public demand snapshots; filesystem bindings exist only in trusted parameters."""
from typing import Literal
from backend.domain.validation import combination
from pydantic import BaseModel,ConfigDict,Field,StrictInt,StrictFloat,model_validator

TRAFFIC_SKILL = 'traffic-generation-skill'
METHOD_LABELS = {
    'random': '随机车流', 'od_pair': '指定起终点（Edge ID）', 'geo_od': '经纬度 OD 数据',
    'taz_od': '交通分区 OD 矩阵', 'turn_ratio': '交叉口转向比例',
    'detector': '道路检测器流量', 'gps': 'GPS 轨迹',
}
ROLES={'edge_od','od_data','zones','od_matrix','inflows','turns','detectors','counts','route_pool','gps'}
REQUIRED_ROLES={'random':(),'od_pair':(),'geo_od':('od_data',),'taz_od':('zones','od_matrix'),
    'turn_ratio':('inflows','turns'),'detector':('counts',),'gps':('gps',)}
ROLE_LABELS={'edge_od':'Edge OD 数据','od_data':'经纬度 OD 数据','zones':'交通分区','od_matrix':'分区 OD 矩阵',
    'inflows':'入口流量','turns':'转向比例','detectors':'检测器位置映射','counts':'检测器计数',
    'route_pool':'候选路线池','gps':'GPS 轨迹'}

def allowed_roles(method):
    if not method:
        return ROLES
    roles = set(REQUIRED_ROLES[method])
    if method == 'od_pair':
        roles.add('edge_od')
    if method == 'detector':
        roles.update(('detectors', 'route_pool'))
    return roles


class TrafficRequest(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    output_dir:str|None=Field(default=None,min_length=1,max_length=4096)
    method:Literal['random','od_pair','geo_od','taz_od','turn_ratio','detector','gps']|None=None
    network_id:str|None=Field(default=None,min_length=1,max_length=128)
    source_sha256:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    traffic_level:Literal['light','medium','heavy']|None=None
    begin:StrictFloat=Field(default=0,ge=0)
    end:StrictFloat=Field(default=3600,gt=0)
    vehicle_count:StrictInt|None=Field(default=None,gt=0)
    rate_vph:StrictFloat|None=Field(default=None,gt=0)
    arrival_process:Literal['poisson','uniform','constant']|None=None
    vehicle_class:Literal['passenger','bus','truck','bicycle']='passenger'
    seed:StrictInt=Field(default=42,ge=0,le=2147483647)
    origin:str|None=Field(default=None,min_length=1,max_length=200)
    destination:str|None=Field(default=None,min_length=1,max_length=200)
    via_edge_ids:list[str]=Field(default_factory=list,max_length=1000)
    inputs:dict[str,str]=Field(default_factory=dict)
    crs:Literal['EPSG:4326','local_xy']='EPSG:4326'
    time_origin:str|None=Field(default=None,max_length=80)
    engine:Literal['route_sampler','dfrouter']='route_sampler'
    max_snap_distance_m:StrictFloat=Field(default=100,gt=0)
    gps_fill_gaps_m:StrictFloat=Field(default=0,ge=0)
    scale:StrictFloat=Field(default=1,gt=0)

    @property
    def admin_zones(self):
        return self.inputs.get('zones', '').startswith('admin_')

    @property
    def edge_csv(self):
        return self.method == 'od_pair' and ('edge_od' in self.inputs or 'edge_od' in getattr(self,'input_files',{}))

    @model_validator(mode='after')
    def valid_values(self):
        if self.method == 'od_pair':
            if self.edge_csv and (self.origin or self.destination or self.via_edge_ids or
                                  self.vehicle_count is not None or self.rate_vph is not None):
                raise ValueError('Edge OD CSV 与单组起终点、途经道路、总数或流率不能混用')
            if self.traffic_level is not None:
                raise ValueError('指定起终点请提供车辆总数或小时流率，不支持车流程度')
            if self.arrival_process is not None:
                raise ValueError('指定起终点由 SUMO 根据总数或小时流率安排发车')
        elif self.arrival_process is None:
            self.arrival_process = 'poisson'
        if self.method == 'random' and self.arrival_process != 'poisson':
            raise ValueError('随机车流仅支持泊松发车')
        if self.admin_zones and (not self.network_id or self.inputs['zones'] != 'admin_' + self.network_id
                                 or self.vehicle_class != 'passenger'):
            raise ValueError('自动分区仅适用于本次下载的原路网及乘用车，请提供匹配的交通分区。')
        if self.end<=self.begin:raise combination('invalid_window', ['begin', 'end'], '结束时间必须晚于开始时间')
        if self.vehicle_count is not None and self.rate_vph is not None:raise combination('conflicting_quantities', ['vehicle_count', 'rate_vph'], '车辆总数和小时流率只能选择一种')
        if set(self.inputs)-allowed_roles(self.method):raise ValueError('未知车流文件角色')
        import re
        if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',v) for v in self.inputs.values()):
            raise ValueError('输入必须是已登记资源编号，不能是路径')
        return self

    def required_missing(self):
        missing=[]
        if not self.method:missing.append('method')
        if not self.network_id:missing.append('network_id')
        if self.method == 'random':
            if self.vehicle_count is None and self.rate_vph is None and not self.traffic_level:missing.append('traffic_level')
        if self.method == 'od_pair' and not self.edge_csv:
            missing.extend(k for k in ('origin','destination') if not getattr(self,k))
            if self.vehicle_count is None and self.rate_vph is None:
                missing.append('vehicle_count')
        if self.method:missing.extend('inputs.'+r for r in REQUIRED_ROLES[self.method] if r not in self.inputs)
        if self.method=='detector' and self.engine=='dfrouter' and 'detectors' not in self.inputs:missing.append('inputs.detectors')
        return missing

    @staticmethod
    def check_missing(missing):
        if missing:
            labels = {'vehicle_count':'车辆总数或小时流率（二选一）','origin':'起点道路','destination':'终点道路'}
            raise ValueError('车流参数尚缺：'+', '.join(labels.get(k,k) for k in missing))

    def validate_complete(self):
        missing=self.required_missing()
        if getattr(self,'source_file',None):missing=[k for k in missing if k!='network_id']
        self.check_missing(missing)

class TrafficParameters(TrafficRequest):
    source_file:str
    input_files:dict[str,str]=Field(default_factory=dict)
    def validate_complete(self):
        missing=[k for k in self.required_missing() if k!='network_id' and not (k.startswith('inputs.') and k[7:] in self.input_files)]
        self.check_missing(missing)
        if set(self.input_files) - allowed_roles(self.method):
            raise ValueError('当前车流方式不接受该文件')
        if self.edge_csv and set(self.input_files) != {'edge_od'}:
            raise ValueError('请提供 Edge OD CSV 文件')
        if not self.source_sha256:raise ValueError('执行需要源路网版本摘要')
