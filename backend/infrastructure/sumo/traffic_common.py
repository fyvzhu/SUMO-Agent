"""Native process runner and deterministic, auditable demand construction."""
import sys
from pathlib import Path
import xml.etree.ElementTree as ET
from .environment import find_binary
from .process_runner import run_process
from .network_topology import demand_boundaries
from .traffic_io import number,write,xml
from backend.infrastructure.logging import logger

def load_sumo_lib(runtime):
    import importlib,importlib.util
    if importlib.util.find_spec('sumolib') is None:
        directory=find_binary('sumo',runtime.sumo_home).parent.parent/'tools'
        if not (directory/'sumolib/__init__.py').is_file():raise ValueError('SUMO 安装中缺少 tools/sumolib')
        sys.path.insert(0,str(directory));importlib.invalidate_caches()
    return importlib.import_module('sumolib')

def tool(runtime,name):
    binary=find_binary('sumo',runtime.sumo_home)
    roots=([Path(runtime.sumo_home)] if runtime.sumo_home else [])+[binary.parent.parent]
    candidate=next((r/'tools'/name for r in roots if (r/'tools'/name).is_file()),None)
    if candidate is None:raise ValueError('未找到 SUMO 工具 '+name)
    return [sys.executable,str(candidate)]

async def native(command,run):
    logger.debug('Traffic native tool={} arguments={}',Path(command[0]).name,len(command)-1)
    try:output=await run_process([str(v) for v in command])
    except Exception as exc:
        run.content.setdefault('commands',[]).append({'argv':[str(v) for v in command],'error':str(exc)})
        run.save();raise
    run.content.setdefault('commands',[]).append({'argv':[str(v) for v in command],'output':output});run.save()
    return output

def demand_root(parameters):
    root=ET.Element('routes');ET.SubElement(root,'vType',id='traffic_type',vClass=parameters.vehicle_class)
    return root

def allowed_edges(net,parameters):return [e for e in net.getEdges() if not e.getID().startswith(':') and e.allows(parameters.vehicle_class)]

def demand_rate(parameters):
    if parameters.rate_vph is not None:return parameters.rate_vph
    raise ValueError('需求等级必须先经过路网负载标定，不能按 Edge 数量推算流率')

def conditional_poisson(rng, size, begin, end):
    from fractions import Fraction
    from math import ceil
    # Given N arrivals of a homogeneous Poisson process, the times are
    # sorted independent uniform draws. SUMO stores time in milliseconds.
    start, stop = (ceil(Fraction(str(t)) * 1000) for t in (begin, end))
    if start >= stop:
        raise ValueError('发车时段内没有可用的毫秒时刻，请调整开始或结束时间。')
    return sorted(rng.randrange(start, stop) / 1000 for _ in range(size))


def poisson_departures(begin, end, rate, rng, max_vehicles=None):
    intensity = number(rate, '小时流率', positive=True) / 3600
    time = begin
    result = []
    while True:
        time += rng.expovariate(intensity)
        if time >= end:
            return result
        if max_vehicles is not None and len(result) >= max_vehicles:
            raise ValueError('实际泊松样本超过车辆预算，未截断样本或启动试跑')
        result.append(time)


def departures(parameters,rng,begin=None,end=None,count=None,rate=None):
    begin=parameters.begin if begin is None else begin;end=parameters.end if end is None else end
    if count is None:count=parameters.vehicle_count
    if count is not None:
        count=number(count,'车辆数',integer=True)
        return sorted(rng.uniform(begin,end) for _ in range(count))
    rate=demand_rate(parameters) if rate is None else rate
    rate=number(rate,'小时流率',positive=True)
    if parameters.arrival_process=='poisson':
        return poisson_departures(begin, end, rate, rng)
    count=round(rate*(end-begin)/3600)
    if parameters.arrival_process=='uniform':return sorted(rng.uniform(begin,end) for _ in range(count))
    return [begin+i*(end-begin)/max(1,count) for i in range(count)]

def resolve_edge(net,reference,parameters):
    if net.hasEdge(reference):edge=net.getEdge(reference)
    else:
        matches=[e for e in allowed_edges(net,parameters) if e.getName()==reference]
        if len(matches)!=1:raise ValueError('道路名称未唯一定位，请查询并提供具体方向的 Edge ID：'+reference)
        edge=matches[0]
    if edge.getID().startswith(':') or not edge.allows(parameters.vehicle_class):raise ValueError('目标道路不存在或不允许该车型')
    return edge

def add_trip(root,depart,origin,destination,index,via=()):
    attrs={'id':'traffic_'+str(index),'depart':f'{depart:.6f}','from':origin,'to':destination,'type':'traffic_type','departLane':'best'}
    if via:attrs['via']=' '.join(via)
    ET.SubElement(root,'trip',attrs)

async def random_pool(parameters,net,run,runtime,size=200):
    trips=run.work/'candidate.trips.xml';routes=run.work/'candidate.rou.xml'
    command=tool(runtime,'randomTrips.py')+['-n',parameters.source_file,'-o',str(trips),'-r',str(routes),
        '-b','0','-e',str(size),'-p','1','--seed',str(parameters.seed),'--fringe-factor','max',
        '--vehicle-class',parameters.vehicle_class,'--validate','--allow-fringe']
    await native(command,run)
    root=xml(routes);paths=[v.get('edges','').split() for v in root.iter('route') if v.get('edges')]
    if not paths:raise ValueError('没有可达的边界入口/出口，请选择入口或修正路网')
    entries, exits = demand_boundaries(net, parameters.vehicle_class)
    valid = [path for path in paths if len(path) > 1 and path[0] in entries and path[-1] in exits]
    if not valid:
        raise ValueError('边界随机候选未通过入口/出口检查')
    if len(valid) < len(paths):
        logger.info('[边界分析] 已排除 {} 条不符合实体边界或车辆通行条件的候选路线。', len(paths)-len(valid))
    return valid

async def route_and_validate(parameters,run,runtime,generated,allow_empty=False):
    result=run.reserve('.rou.xml','traffic')
    input_root=xml(generated)
    empty=not any(input_root.findall(tag) for tag in ('trip','flow','vehicle','person','personFlow'))
    if empty:
        if not allow_empty:raise ValueError('车流构建器没有产生有效需求，未发布空结果')
        root=input_root;write(result,root)
        logger.info('[车流准备] 本次抽样未产生车辆，跳过路由，继续检查 SUMO 加载。')
    elif parameters.method=='random':
        # The random builder routes before its full-horizon load measurement.
        # Preserve those exact vehicles/times; validation below still checks
        # permissions, every connection and actual loading of every route.
        root=input_root;write(result,root)
    else:
        command = [find_binary('duarouter',runtime.sumo_home),'-n',parameters.source_file,'-r',generated,
                   '-o',result,'--seed',parameters.seed,'--begin',parameters.begin,'--end',parameters.end,
                   '--precision','6']
        if parameters.method == 'detector' and parameters.engine == 'route_sampler':
            # A shorter OD alternative can bypass the very detector we fitted.
            command.append('--skip-new-routes')
        await native(command, run)
        root=xml(result)
    vehicles=root.findall('vehicle')
    if parameters.edge_csv:
        # duarouter expands each flow into <flow id>.<index>. Check each group
        # independently so a matching aggregate cannot hide a dropped OD.
        flows = {f.get('id'):f for f in input_root.findall('flow')}
        group_counts = dict.fromkeys(flows, 0)
    if parameters.method=='random':
        def measured_signature(tree):
            return [(v.get('id'),float(v.get('depart')),v.get('type'),v.get('departLane'),
                     v.find('route').get('edges')) for v in tree.findall('vehicle')]
        if measured_signature(input_root)!=measured_signature(root):
            raise ValueError('最终发布路线与负载试跑的车辆/出发时间/车型/车道不一致，未发布未经验证的结果')
    if root.findall('flow'):raise ValueError('车流输出尚未展开为明确车辆，无法核对数量')
    sumolib=load_sumo_lib(runtime)
    net=sumolib.net.readNet(parameters.source_file)
    types={v.get('id'):v.get('vClass','passenger') for v in root.findall('vType')}
    actual_classes=set()
    for vehicle in vehicles:
        route=vehicle.find('route');path=route.get('edges','').split() if route is not None else []
        if not path:raise ValueError('存在没有路线的车辆')
        actual=types.get(vehicle.get('type'),'passenger')
        if not (parameters.method=='detector' and parameters.engine=='dfrouter') and actual!=parameters.vehicle_class:
            raise ValueError('生成车辆类型与请求车型不符')
        actual_classes.add(actual)
        for eid in path:resolve_edge(net,eid,parameters.model_copy(update={'vehicle_class':actual}))
        for a,b in zip(path,path[1:]):
            if net.getEdge(b) not in net.getEdge(a).getAllowedOutgoing(actual):raise ValueError('生成路线包含不连续路段')
        depart=number(vehicle.get('depart'),'出发时间')
        if parameters.edge_csv:
            group = vehicle.get('id', '').rpartition('.')[0]
            flow = flows.get(group)
            if flow is None:
                raise ValueError('无法核对生成车辆所属的 Edge OD 记录')
            if (path[0] != flow.get('from') or path[-1] != flow.get('to') or
                    not float(flow.get('begin')) <= depart < float(flow.get('end'))):
                raise ValueError(f"Edge OD CSV 第{group.split('_')[-1]}行的车辆起终点或时段不符")
            group_counts[group] += 1
        if not parameters.begin<=depart<parameters.end:raise ValueError('生成车辆时间越界')
    if parameters.edge_csv:
        for group, count in group_counts.items():
            expected = flows[group].get('number')
            if not count or (expected is not None and int(expected) != count):
                raise ValueError(f"Edge OD CSV 第{group.split('_')[-1]}行的发车数量不符")
    # Read every route, not only the default first route-loading window.
    await native([find_binary('sumo',runtime.sumo_home),'-n',parameters.source_file,'-r',result,
        '--route-steps','0','--begin',parameters.begin,'--end',parameters.begin,'--no-step-log','true'],run)
    write(result,root)
    return result,len(vehicles),{'sumo_load':'pass','strict_routing':True,'routing_status':'not_applicable_empty' if empty else 'pass',
        'simulation_executed':False,'vehicle_classes':sorted(actual_classes)}
