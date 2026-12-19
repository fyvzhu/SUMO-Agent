"""Prospective I-N experiment. Reuse H's sandbox, dynamic simulator and scoring ABI."""
from feedback_g import *
import feedback_f
import subprocess

SPEC = """
grid 简化网格 nx ny road_length_m lanes
place_area 地名下载 location
coordinate_radius 中心与半径下载 center_lon center_lat radius_km
bbox 矩形下载 bbox[]
polygon 多边形下载 @area
od_extent OD点范围下载 @area
taz_extent 交通分区范围下载 @area
q.summary 路网概况
q.search_roads 按名称找道路 road_name
q.road_details 道路属性 edge_ids[]
q.search_junctions 路口查询 junction_id|road_names[]
q.lane_details 车道属性 lane_ids[]
q.connections 道路连接关系 edge_ids[]
q.compare 比较版本 @other_file
q.validate 可用性校验
q.visualize 只返回查看入口暂不绘图
edit.set_speed 修改限速 lane_ids[]|edge_ids[] speed_kmh
edit.delete_edges 删除道路 edge_ids[]
edit.set_lane_count 修改车道数 edge_ids[] num_lanes
edit.set_permissions 车辆通行权限 lane_ids[]|edge_ids[] allow[]|disallow[]
edit.set_oneway 改单向 edge_ids[] keep_edge_ids[]
edit.set_connections 增删转向连接 connections[]
edit.crop 裁剪 crop_edge_ids[]|bbox[]
edit.add_edge 新建道路 new_edge
draw.network 全网底图
draw.edges 高亮道路 edge_ids[]
draw.junctions 高亮路口 junction_ids[]
draw.connections 道路连接图 edge_ids[]
draw.diff 差异图 @other_file
gen.random 随机生成 traffic_level|vehicle_count|rate_vph
gen.od_pair 单组道路OD或批量道路OD表 origin destination vehicle_count|rate_vph ?via_edge_ids[] ?@edge_od
gen.geo_od 经纬度OD @od_data ?crs
gen.taz_od 分区矩阵 @zones @od_matrix
gen.turn_ratio 入口流量和转向生成 @inflows @turns
gen.detector 检测器拟合 @counts ?@detectors ?@route_pool ?engine
gen.gps 轨迹生成 @gps ?crs
stat.vehicle_total 车辆总数
stat.vehicle_types 车型分布
stat.time_distribution 发车分布 interval
stat.od_distribution OD分布
stat.edge_usage 道路途经车辆数 road
stat.vehicle_route 单车路线 vehicle_id
stat.turn_ratio 路口转向比例 junction_id approach
change.adjust_vehicles 增减车辆 direction count vehicle_class
change.adjust_od 指定OD增减 direction count vehicle_class origin destination begin end
change.scale_global 全局缩放 factor
change.scale_local 局部缩放改变车辆总数 road factor
change.redistribute_vehicle_mix 车型比例重分配 vehicle_mix[]
change.reroute 保持总数绕行 road percentage
"""
VIEWS={'q.summary':'network','q.road_details':'edges','q.search_junctions':'junctions',
       'q.connections':'connections','q.compare':'diff'}

def catalog_for(arm):
    rows={}
    for row in SPEC.strip().splitlines():
        op,desc,*args=row.split()
        if arm>='J' and op.startswith('draw.'):
            continue
        if '.' in op:
            args.insert(0,'@source_file')
        if op.startswith(('stat.','change.')):
            args.insert(1,'@demand_file')
        if op.startswith('gen.'):
            args.extend('?begin ?end ?seed ?vehicle_class'.split())
        if arm>='J' and op in VIEWS:
            desc+='或'+dict(network='全图',edges='高亮道路',junctions='高亮路口',connections='连接图',diff='差异图')[VIEWS[op]]
            args.append('?view')
        rows[op]=(desc,args)
    assert set(rows)==set(tools)-({k for k in tools if k.startswith('draw.')} if arm>='J' else set())
    return rows

def prompt(arm):
    body=[' '.join([op,desc,*args]) for op,(desc,args) in catalog_for(arm).items()]
    return PROMPT_G.split('\ngrid ')[0]+"""
下列每项为独立操作，仅填该行参数。? 可选，| 互斥选一，其余必填。缺失可以先提问。ID大小写不变，数组即使单项也需用数组。@source_file 路网，@demand_file 车流。
""" + '\n'.join(body)+"""
bbox顺序西南东北。road_length_m为路口间距米。lane_ids为车道，edge_ids为道路；改单向时包括双向全部道路，keep_edge_ids仅保留方向。connections每项{from_edge,to_edge,from_lane:整数,to_lane:整数,action:add/delete}。new_edge为{id,from_junction,to_junction,num_lanes,speed_kmh,name,geometry:straight,bidirectional:布尔}。
traffic_level为light/medium/heavy。gen.od_pair给@edge_od时替代起终点和数量/流率。detectors是映射，检测器编号或原生分钟测量需要，后者engine=dfrouter。用户指定候选池时需要route_pool。
interval单位秒，approach为进口道路；direction为increase/decrease，factor为1加有符号变化率，vehicle_mix每项{vehicle_class,percentage}。
""" + ("""文字查询不填view。用户要实际绘图则在对应查询params填view="map"，保留定位编号，路口绘图给junction_id。只说画图尚未说明图的内容，需先询问范围或重点。""" if arm>='J' else
       '文字查询用q，实际绘图用draw。只说画图尚未说明图的内容，需先询问范围或重点。')+'\nrewrite'+PROMPT_G.rsplit('\nrewrite',1)[1]

def compile_action(obj,arm):
    op=obj['tool']
    spec=catalog_for(arm)
    if op not in spec:
        if not op and obj['ask']:
            return
        raise ValueError('请按操作目录选用有效工具')
    args=obj['params']
    for k,v in tools[op][1].items():
        if args.get(k)==v:
            args.pop(k)
    fields=spec[op][1]
    allowed={s.strip('?').removesuffix('[]') for f in fields for s in f.split('|') if '@' not in s}
    unknown=args.keys()-allowed
    if unknown:
        raise ValueError('不属于该操作参数 '+str(sorted(unknown)))
    if not obj['ask']:
        for field in fields:
            if field.startswith(('?','@')) or (op=='gen.od_pair' and obj['files'].get('edge_od')):
                continue
            opts=field.split('|')
            used=[f for f in opts if args.get(f.removesuffix('[]')) not in (None,'',[])]
            if len(used)!=1:
                raise ValueError('必需且仅选一 '+field)
            if used[0].endswith('[]') and not isinstance(args[used[0][:-2]],list):
                raise ValueError('要求数组 '+used[0])
    view=args.pop('view',None)
    if view is not None:
        if view!='map' or op not in VIEWS:
            raise ValueError('地图输出需view=map')
        if op=='q.search_junctions':
            if not obj['ask'] and not args.get('junction_id'):
                raise ValueError('需要路口编号junction_id')
            if args.get('junction_id'):
                args['junction_ids']=[args.pop('junction_id')]
        obj['tool']='draw.'+VIEWS[op]

def parse(raw,arm):
    obj=json.loads(raw)
    for field,kind in dict(tool=str,ask=str,params=dict,files=dict).items():
        if not isinstance(obj,dict) or not isinstance(obj.get(field),kind):
            raise ValueError('检查字段 '+field)
    compile_action(obj,arm)
    return obj

def install(arm):
    old=driver.decode
    def decode_arm(raw,refs,users,gate_fn,require_aux):
        obj=parse(raw,arm)
        return old(json.dumps(obj,ensure_ascii=False),refs,users,gate_fn,False)
    driver.decode=decode_arm
    if arm>='K':
        from agent_policy import policy
        driver.decide_e=policy(arm,catalog_for(arm))

def run_arm(arm):
    for d in (arm,arm+'0','run_'+arm,'run_'+arm+'0'):
        (RUN/d).mkdir(exist_ok=True)
    if 'worker' in sys.argv:
        asyncio.run(worker_f(arm))
        return
    install(arm)
    p=subprocess.Popen([sys.executable,__file__,arm,'worker'])
    try:
        asyncio.run(run_f(arm,prompt(arm),semantic,False))
        if p.wait(900):
            raise RuntimeError('worker failed')
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait()

if __name__=='__main__':
    run_arm(sys.argv[1])
