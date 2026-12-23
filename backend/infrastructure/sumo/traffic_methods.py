"""Method-specific native pipelines and strict, explicit data semantics."""
import math
from backend.infrastructure.logging import logger
from collections import defaultdict
from pathlib import Path
import xml.etree.ElementTree as ET
from .traffic_common import add_trip,allowed_edges,demand_root,departures,native,random_pool,resolve_edge,tool
from .traffic_io import turn_rows,coordinates,interval,is_xml,number,require,snap,table,time_value,write,xml
from .environment import find_binary

def file_for(parameters,role):
    if role not in parameters.input_files:raise ValueError('缺少输入文件：'+role)
    return Path(parameters.input_files[role])

async def random_demand(p,net,run,runtime,rng):
    from .traffic_calibration import calibrate, classify_load, measure, normalize_metrics, sampled_routes, select_attempt
    pool=await random_pool(p,net,run,runtime)
    logger.info('[边界分析] 已检查车型权限及边界方向，候选路线 {} 条，覆盖入口 {} 个、出口 {} 个。',
                len(pool), len({r[0] for r in pool}), len({r[-1] for r in pool}))
    calibration=None;rate=p.rate_vph
    if p.vehicle_count is not None:
        rate = p.vehicle_count * 3600 / (p.end - p.begin)
    level = p.traffic_level if rate is None else None
    if level:
        calibration=await calibrate(p,net,pool,run,runtime)
        rate=calibration['rates'][level]
    attempts = []
    lower = upper = None
    # Signalized grids can switch sharply from moderate queues to spillback.
    # Allow bisection near that transition within the configured trial budget.
    attempts_limit = max(4, runtime.traffic_probe_limit) if level == 'heavy' and net.getTrafficLights() else 4
    for attempt in range(attempts_limit):
        if (p.vehicle_count if p.vehicle_count is not None else rate*(p.end-p.begin)/3600)>runtime.traffic_max_vehicles:
            raise ValueError('随机需求超过本次车辆预算，请缩短时段或明确较低流率')
        raw, count = sampled_routes(p, pool, rate, run.work/f'unrouted-{attempt}.rou.xml',
                                    max_vehicles=runtime.traffic_max_vehicles)
        generated=run.work/f'demand-{attempt}.rou.xml'
        if count:
            await native([find_binary('duarouter',runtime.sumo_home),'-n',p.source_file,'-r',raw,
                '-o',generated,'--seed',p.seed,'--begin',p.begin,'--end',p.end,'--precision','6'],run)
            if len(xml(generated).findall('vehicle'))!=count:
                raise ValueError('严格路由改变了请求车辆数，未发布缩减后的需求')
        else:
            raw.rename(generated)
        # SUMO uses millisecond time internally. Measure the actual routed XML,
        # rather than continuous departures that a later router would quantize.
        metrics=await measure(p,generated,run.work/f'load-{attempt}',runtime,planned=count)
        if calibration:
            metrics=normalize_metrics(metrics,calibration['free_flow_reference'])
        achieved=classify_load(metrics);target_met=achieved==level if level else None
        grades = {'light':'轻', 'medium':'中', 'heavy':'重', 'unobserved':'无有效观测', None:'未指定'}
        logger.info('[效果验证] 第 {} 轮计划 {} 辆，进入 {} 辆，完成 {} 辆，目标 {}，实测 {}。',
                    attempt+1, count, metrics.get('inserted'), metrics.get('completed'),
                    grades.get(level, level), grades.get(achieved, achieved))
        logger.info('[负载实测] 平均速度 {:.2f} 米/秒，平均发车延迟 {:.2f} 秒，最大排队 {:.2f} 米。',
                    metrics['mean_speed_mps'], metrics['mean_depart_delay_s'], metrics['max_queue_m'])
        attempts.append({'rate_vph':rate,'achieved_level':achieved,'metrics':metrics})
        if not level or achieved == 'unobserved' or p.end - p.begin < runtime.traffic_probe_seconds:
            break
        # Long simulations can collapse after a seemingly healthy short probe.
        # Keep the least congested verified heavy sample if a lower rate misses.
        if target_met:
            if level != 'heavy':
                break
            if (metrics['speed_ratio'] >= .35 and
                    metrics['production_vkm_h'] >= .6 * calibration['peak_production_vkm_h']):
                break
        if attempt + 1 == attempts_limit:
            break
        ranks = {'light':0, 'medium':1, 'heavy':2}
        if ranks[achieved] >= ranks[level]:
            upper = rate
        else:
            lower = rate
        if upper and lower:
            next_rate = (lower + upper) / 2
        elif upper:
            next_rate = upper * .8
            if level == 'medium' and metrics['speed_ratio'] < .35:
                # Start with a wider bracket if congestion is already severe.
                next_rate = (min(calibration['rates']['light'], upper * .5) + upper) / 2
            if target_met:
                # Seek the closest lower transition observed in the short trials.
                candidates = [p['rate_vph'] for p in calibration['probes']
                              if next_rate <= p['rate_vph'] < upper and classify_load(p['metrics']) == 'medium']
                next_rate = max(candidates, default=next_rate)
        else:
            next_rate = lower * 1.25
        if next_rate*(p.end-p.begin)/3600>runtime.traffic_max_vehicles:
            break
        logger.info('[反馈调整] {}，发车率由 {:.1f} 调整至 {:.1f} 辆/小时，继续试跑。',
                    '路内通行明显受阻' if target_met else '实测负载未达目标', rate, next_rate)
        rate = next_rate
    selected = select_attempt(attempts, level)
    if selected != len(attempts) - 1:
        generated = run.work/f'demand-{selected}.rou.xml'
        rate = attempts[selected]['rate_vph']
        metrics = attempts[selected]['metrics']
        count = metrics['planned']
        achieved = attempts[selected]['achieved_level']
        target_met = achieved == level
        logger.info('[效果验证] 选用第 {} 轮已验证的车流及对应实测结果。', selected + 1)
    if target_met is False:
        logger.warning('[效果验证] 目标{}度未达到，最终实测为{}，已保留所选轮次的实际指标。',
                       grades[level], grades[achieved])
    report={'boundary_only':True,'candidate_routes':len(pool),
        'expected_vehicles':p.vehicle_count if p.vehicle_count is not None else rate*(p.end-p.begin)/3600,
        'requested_departures':count,'rate_vph':rate,'simulation_executed':True,
        'load_metrics':metrics,'achieved_level':achieved,'target_level':level,'target_met':target_met,
        'feedback_attempts':attempts, 'selected_attempt':selected}
    if calibration:
        report.update(calibration_cache=calibration['cache'],capacity_vph=calibration['capacity_vph'],
                      calibration_key=calibration['cache_key'])
        run.content['calibration']=calibration
    return generated,report

def edge_flows(p, net, runtime):
    from .edge_od import EdgeOD, read_edge_od, batch_summary
    if p.edge_csv:
        rows = read_edge_od(file_for(p, 'edge_od'), p, net.hasEdge)
        report = batch_summary(rows)
    else:
        rows = [EdgeOD(0, p.origin, p.destination, p.begin, p.end, p.vehicle_count, p.rate_vph)]
        report = {}
    root = demand_root(p)
    total = 0
    checked = set()
    for row in rows:
        try:
            expected = row.count if row.count is not None else row.rate * (row.end-row.begin) / 3600
            if not math.isfinite(expected) or total + math.ceil(expected) > runtime.traffic_max_vehicles:
                raise ValueError('指定起终点需求超过车辆预算，请降低数量或小时流率。')
            total += math.ceil(expected)
            targets = [resolve_edge(net, ref, p) for ref in (row.origin, *p.via_edge_ids, row.destination)]
            for a, b in zip(targets, targets[1:]):
                if (a,b) not in checked:
                    if not net.getShortestPath(a, b, vClass=p.vehicle_class)[0]:
                        raise ValueError(f'指定起终点或途经道路不可达：{a.getID()} → {b.getID()}（{p.vehicle_class}）')
                    checked.add((a,b))
        except ValueError as exc:
            prefix = f'Edge OD CSV 第{row.line}行：' if row.line else ''
            logger.warning('[指定路径] {}{}', prefix, exc)
            raise ValueError(prefix + str(exc)) from exc
        origin, destination = targets[0].getID(), targets[-1].getID()
        attrs = {'id':f'traffic_{row.line}' if row.line else 'traffic', 'from':origin, 'to':destination,
                 'type':'traffic_type', 'begin':str(row.begin), 'end':str(row.end),
                 'departLane':'free', 'departPos':'random_free', 'departSpeed':'random'}
        via = [edge.getID() for edge in targets[1:-1]]
        if via:
            attrs['via'] = ' '.join(via)
        if row.count is not None:
            attrs['number'] = str(row.count)
        else:
            attrs['vehsPerHour'] = str(row.rate)
        if not row.line:
            report.update(origin=origin, destination=destination, via_edge_ids=via)
            if row.count is not None:
                report['expected_exact_count'] = row.count
            else:
                report['rate_vph'] = row.rate
        ET.SubElement(root, 'flow', attrs)
    if p.edge_csv:
        logger.info('[Edge OD] 已核对 {} 组需求、{} 对可达路径，按开始时间排序生成 SUMO 车流。', len(rows), len(checked))
    else:
        logger.info('[指定起终点] {} 至 {}，途经 {} 段，按 {} 生成 SUMO 车流。',
                    report['origin'], report['destination'], len(report['via_edge_ids']),
                    f'{p.vehicle_count} 辆' if p.vehicle_count is not None else f'{p.rate_vph:g} 辆/小时')
    return root, report


async def od_pair(p,net,run,runtime,rng):
    import asyncio
    root, report = await asyncio.to_thread(edge_flows, p, net, runtime)
    return write(run.work/'demand.trips.xml', root), report

async def geo_od(p,net,run,runtime,rng):
    rows=table(file_for(p,'od_data'));root=demand_root(p);records=[];index=0;seen=set()
    for row_number,row in enumerate(rows,2):
        aliases={'O_lon':'origin_lon','O_lat':'origin_lat','D_lon':'destination_lon','D_lat':'destination_lat','O_time_relative':'depart'}
        row={aliases.get(k,k):v for k,v in row.items()}
        require(row,['origin_lon','origin_lat','destination_lon','destination_lat'])
        if row.get('trip_id'):
            if row['trip_id'] in seen:raise ValueError('OD trip_id 重复')
            seen.add(row['trip_id'])
        a=snap(net,row['origin_lon'],row['origin_lat'],p);b=snap(net,row['destination_lon'],row['destination_lat'],p)
        if row.get('depart') is not None:
            if 'vehicle_count' in row:raise ValueError('逐车 depart 与聚合 vehicle_count 不能混用')
            times=[time_value(row['depart'],p.time_origin)]
            if not p.begin<=times[0]<p.end:raise ValueError('OD 记录出发时间越界')
        else:
            require(row,['vehicle_count']);begin,end=interval(row,p)
            count=number(row['vehicle_count'],'车辆数',integer=True)
            times=departures(p,rng,begin,end,count=count)
        for time in times:add_trip(root,time,a.getID(),b.getID(),index);index+=1
        records.append({'row':row_number,'origin':a.getID(),'destination':b.getID(),'vehicles':len(times)})
    root[:]=[root[0]]+sorted(list(root)[1:],key=lambda e:float(e.get('depart')))
    return write(run.work/'demand.trips.xml',root),{'input_records':len(rows),'mapped_records':records,'expected_exact_count':index}

async def taz_od(p,net,run,runtime,rng):
    from .traffic_zones import build_zones
    zones=build_zones(file_for(p,'zones'),net,p)
    zone_ids={t.get('id') for t in zones.findall('taz')}
    taz=write(run.work/'districts.taz.xml',zones)
    source=file_for(p,'od_matrix');relations=ET.Element('data');expected=0
    if is_xml(source):
        root=xml(source)
        for window in root.findall('interval'):
            begin,end=interval(window.attrib,p);target=ET.SubElement(relations,'interval',begin=str(begin),end=str(end))
            for row in window.findall('tazRelation'):
                require(row.attrib,['from','to','count']);count=number(row.get('count'),'OD 数量',integer=True)
                if row.get('from') not in zone_ids or row.get('to') not in zone_ids:raise ValueError('OD 矩阵引用未知分区')
                ET.SubElement(target,'tazRelation',{'from':row.get('from'),'to':row.get('to'),'count':str(count)})
                expected+=count
    else:
        for row in table(source):
            require(row,['origin_zone','destination_zone','vehicle_count']);begin,end=interval(row,p)
            if row['origin_zone'] not in zone_ids or row['destination_zone'] not in zone_ids:raise ValueError('OD 矩阵引用未知分区，编号区分前导零')
            count=number(row['vehicle_count'],'OD 数量',integer=True);expected+=count
            window=ET.SubElement(relations,'interval',begin=str(begin),end=str(end))
            ET.SubElement(window,'tazRelation',{'from':row['origin_zone'],'to':row['destination_zone'],'count':str(count)})
    if not list(relations):raise ValueError('OD 矩阵没有有效数据')
    matrix=write(run.work/'od.tazrelation.xml',relations);trips=run.work/'demand.trips.xml'
    await native([find_binary('od2trips',runtime.sumo_home),'--taz-files',taz,'--tazrelation-files',matrix,
        '--vtype','traffic_type','--seed',p.seed,'--scale',p.scale,'-o',trips],run)
    root=xml(trips);root.insert(0,demand_root(p)[0]);write(trips,root)
    generated=len(root.findall('trip'))
    if p.scale==1 and generated!=expected:raise ValueError('od2trips 输出数量与矩阵不符')
    return trips,{'zones':len(zone_ids),'matrix_vehicles':expected,'expected_exact_count':generated,'scale':p.scale}

async def turn_ratio(p,net,run,runtime,rng):
    source=file_for(p,'turns');turns=ET.Element('turns');groups=defaultdict(float);seen=set()
    rows = turn_rows(source)
    for row in rows:
        require(row,['from_edge','to_edge','probability']);begin,end=interval(row,p)
        a,b=resolve_edge(net,row['from_edge'],p),resolve_edge(net,row['to_edge'],p)
        if b not in a.getOutgoing():raise ValueError('转向不是当前路网的合法连接')
        prob=number(row['probability'],'转向比例')
        if not 0<=prob<=1:raise ValueError('转向比例必须在0到1之间')
        key=(a.getID(),b.getID(),begin,end)
        if key in seen:raise ValueError('重复转向比例记录')
        seen.add(key);groups[(a.getID(),begin,end)]+=prob
        window=next((w for w in turns if w.get('begin')==str(begin) and w.get('end')==str(end)),None)
        if window is None:window=ET.SubElement(turns,'interval',begin=str(begin),end=str(end))
        ET.SubElement(window,'edgeRelation',{'from':a.getID(),'to':b.getID(),'probability':str(prob)})
    if any(not math.isclose(total,1,abs_tol=1e-6) for total in groups.values()):raise ValueError('每个入口每个时段的转向比例之和必须为1')
    source=file_for(p,'inflows')
    rows=([{**f.attrib,'source_edge':f.get('from'),'vehicle_count':f.get('number')} for f in xml(source).findall('flow')]
        if is_xml(source) else table(source))
    flows=demand_root(p);count=0
    for row in rows:
        require(row,['source_edge']);begin,end=interval(row,p);a=resolve_edge(net,row['source_edge'],p)
        if row.get('vehicle_count') is not None:times=departures(p,rng,begin,end,count=number(row['vehicle_count'],'车辆数',integer=True))
        else:
            require(row,['rate_vph']);times=departures(p,rng,begin,end,rate=number(row['rate_vph'],'入口流率',positive=True))
        # Use explicit departures so route construction cannot silently alter the requested quantity.
        for time in times:
            ET.SubElement(flows,'flow',id='inflow_'+str(count),**{'from':a.getID(),'begin':str(time),'end':str(min(end,time+.001)),'number':'1','type':'traffic_type'});count+=1
    sinks=[e.getID() for e in allowed_edges(net,p) if e.is_fringe(e._outgoing)]
    if not sinks:raise ValueError('未找到合法出口道路')
    generated=run.work/'turn.rou.xml'
    await native([find_binary('jtrrouter',runtime.sumo_home),'-n',p.source_file,'-r',write(run.work/'inflows.xml',flows),
        '-t',write(run.work/'turns.xml',turns),'--sink-edges',','.join(sinks),'--seed',p.seed,'-o',generated],run)
    return generated,{'turn_relations':len(rows),'expected_exact_count':count,'ratio_validation':'sum_1_and_legal_connections'}

async def gps(p,net,run,runtime,rng):
    source=file_for(p,'gps');rows=table(source) if not is_xml(source) else [
        {'vehicle_id':v.get('id'),'timestamp':t.get('time'),'lon':v.get('x'),'lat':v.get('y')}
        for t in xml(source).findall('timestep') for v in t.findall('vehicle')]
    groups=defaultdict(list)
    for row in rows:
        require(row,['vehicle_id','timestamp','lon','lat']);time=time_value(row['timestamp'],p.time_origin)
        x,y=coordinates(net,row['lon'],row['lat'],p)
        # mapTrace may return a prefix when an outlier has no candidates.
        # Validate every point before calling it and again against its result.
        if not any(edge.allows(p.vehicle_class) and not edge.getID().startswith(':')
                for edge,distance in net.getNeighboringEdges(x,y,p.max_snap_distance_m)):
            raise ValueError('轨迹坐标附近没有允许该车型通行的候选道路')
        groups[row['vehicle_id']].append((time,x,y))
    trace=run.work/'gps.trace';mapping={};lines=[]
    for index,(vehicle,points) in enumerate(sorted(groups.items())):
        points.sort();times=[a[0] for a in points]
        if len(points)<2 or len(set(times))!=len(times):raise ValueError('每辆车至少需要两个不同时间的轨迹点')
        if not p.begin<=times[0]<p.end or times[-1]>p.end:raise ValueError('轨迹时间超出生成时段')
        tid='gps_'+str(index);mapping[tid]=(vehicle,times[0]);lines.append(tid+': '+' '.join(f'{x},{y}' for t,x,y in points))
    trace.write_text('\n'.join(lines)+'\n',encoding='utf-8');matched=run.work/'matched.rou.xml'
    await native(tool(runtime,'route/tracemapper.py')+['-n',p.source_file,'-t',str(trace),'-o',str(matched),
        '--delta',str(p.max_snap_distance_m),'--fill-gaps',str(p.gps_fill_gaps_m),'--vehicle-class',p.vehicle_class,'--direction'],run)
    routes={r.get('id'):r.get('edges','') for r in xml(matched).findall('route')}
    if set(routes)!=set(mapping) or any(not r for r in routes.values()):raise ValueError('部分 GPS 轨迹未匹配，未发布不完整车流')
    from .network_query import _distance
    for tid,(name,depart) in mapping.items():
        shapes=[lane.getShape() for edge in routes[tid].split() for lane in resolve_edge(net,edge,p).getLanes() if lane.allows(p.vehicle_class)]
        if any(min(_distance((x,y),shape) for shape in shapes)>p.max_snap_distance_m for t,x,y in groups[name]):
            raise ValueError('部分轨迹点没有被最终匹配路线覆盖，未发布不完整车流')
    root=demand_root(p)
    for tid,(name,depart) in sorted(mapping.items(),key=lambda kv:(kv[1][1],kv[0])):
        vehicle=ET.SubElement(root,'vehicle',id=tid,depart=str(depart),type='traffic_type');ET.SubElement(vehicle,'route',edges=routes[tid])
    return write(run.work/'gps.vehicles.xml',root),{'input_vehicles':len(mapping),'expected_exact_count':len(mapping),
        'mapping':{tid:{'source_id':name,'depart':depart} for tid,(name,depart) in mapping.items()},'fill_gaps_m':p.gps_fill_gaps_m,
        'accuracy':'not_measured_without_ground_truth'}

async def detector(p,net,run,runtime,rng):
    from .traffic_detector import build_detector_demand
    return await build_detector_demand(p,net,run,runtime,rng)

BUILDERS={'random':random_demand,'od_pair':od_pair,'geo_od':geo_od,'taz_od':taz_od,'turn_ratio':turn_ratio,'detector':detector,'gps':gps}
