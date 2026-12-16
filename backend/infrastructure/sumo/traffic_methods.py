"""Method-specific native pipelines and strict, explicit data semantics."""
import math
from backend.infrastructure.logging import logger
from collections import defaultdict
from pathlib import Path
import xml.etree.ElementTree as ET
from .traffic_common import add_trip,allowed_edges,demand_root,departures,native,random_pool,resolve_edge,tool
from .traffic_io import coordinates,interval,is_xml,number,require,snap,table,time_value,write,xml
from .environment import find_binary

def file_for(parameters,role):
    if role not in parameters.input_files:raise ValueError('缺少输入文件：'+role)
    return Path(parameters.input_files[role])

async def random_demand(p,net,run,runtime,rng):
    from .traffic_calibration import calibrate, classify_load, measure, normalize_metrics
    pool=await random_pool(p,net,run,runtime)
    logger.info('[边界分析] 已检查车型权限及边界方向，候选路线 {} 条，覆盖入口 {} 个、出口 {} 个。',
                len(pool), len({r[0] for r in pool}), len({r[-1] for r in pool}))
    calibration=None;rate=p.rate_vph
    level=p.traffic_level if p.vehicle_count is None and rate is None else None
    if level:
        calibration=await calibrate(p,net,pool,run,runtime)
        rate=calibration['rates'][level]
    attempts=[]
    for attempt in range(4):
        if (p.vehicle_count if p.vehicle_count is not None else rate*(p.end-p.begin)/3600)>runtime.traffic_max_vehicles:
            raise ValueError('随机需求超过本次车辆预算，请缩短时段或明确较低流率')
        # Restart the same seeded stream for each trial, including cache hits.
        import random
        sample_rng=random.Random(p.seed)
        root=demand_root(p);times=departures(p,net,sample_rng,rate=rate)
        if len(times)>runtime.traffic_max_vehicles:
            raise ValueError('随机抽样超出本次车辆预算，请降低流率或缩短时段')
        for i,time in enumerate(times):
            path=sample_rng.choice(pool)
            vehicle=ET.SubElement(root,'vehicle',id='traffic_'+str(i),depart=f'{time:.6f}',
                                 type='traffic_type',departLane='best')
            ET.SubElement(vehicle,'route',edges=' '.join(path))
        raw=write(run.directory/f'unrouted-{attempt}.rou.xml',root)
        generated=run.directory/f'demand-{attempt}.rou.xml'
        if times:
            await native([find_binary('duarouter',runtime.sumo_home),'-n',p.source_file,'-r',raw,
                '-o',generated,'--seed',p.seed,'--begin',p.begin,'--end',p.end,'--precision','6'],run)
            if len(xml(generated).findall('vehicle'))!=len(times):
                raise ValueError('严格路由改变了请求车辆数，未发布缩减后的需求')
        else:
            write(generated,root)
        # SUMO uses millisecond time internally. Measure the actual routed XML,
        # rather than continuous departures that a later router would quantize.
        metrics=await measure(p,generated,run.directory/f'load-{attempt}',runtime,planned=len(times))
        if calibration:
            metrics=normalize_metrics(metrics,calibration['free_flow_reference'])
        achieved=classify_load(metrics);target_met=achieved==level if level else None
        grades = {'light':'轻', 'medium':'中', 'heavy':'重', 'unobserved':'无有效观测', None:'未指定'}
        logger.info('[效果验证] 第 {} 轮计划 {} 辆，进入 {} 辆，完成 {} 辆，目标 {}，实测 {}。',
                    attempt+1, len(times), metrics.get('inserted'), metrics.get('completed'),
                    grades.get(level, level), grades.get(achieved, achieved))
        logger.info('[负载实测] 平均速度 {:.2f} 米/秒，平均发车延迟 {:.2f} 秒，最大排队 {:.2f} 米。',
                    metrics['mean_speed_mps'], metrics['mean_depart_delay_s'], metrics['max_queue_m'])
        attempts.append({'rate_vph':rate,'achieved_level':achieved,'metrics':metrics})
        # Short horizons can legitimately end before queues develop. Do not
        # multiply demand to fabricate a jam within a one-second request.
        if not level or target_met or achieved=='unobserved' or p.end-p.begin<runtime.traffic_probe_seconds or attempt==3:
            break
        ranks={'light':0,'medium':1,'heavy':2}
        next_rate=rate*(.7 if ranks[achieved]>ranks[level] else 1.5)
        if next_rate*(p.end-p.begin)/3600>runtime.traffic_max_vehicles:
            break
        logger.info('[反馈调整] 实测负载未达目标，发车率由 {:.1f} 调整至 {:.1f} 辆/小时，继续试跑。', rate, next_rate)
        rate=next_rate
    report={'boundary_only':True,'candidate_routes':len(pool),
        'expected_vehicles':p.vehicle_count if p.vehicle_count is not None else rate*(p.end-p.begin)/3600,
        'requested_departures':len(times),'rate_vph':rate,'simulation_executed':True,
        'load_metrics':metrics,'achieved_level':achieved,'target_level':level,'target_met':target_met,
        'feedback_attempts':attempts}
    if calibration:
        report.update(calibration_cache=calibration['cache'],capacity_vph=calibration['capacity_vph'],
                      calibration_key=calibration['cache_key'])
        run.content['calibration']=calibration
    return generated,report

async def od_pair(p,net,run,runtime,rng):
    a=resolve_edge(net,p.origin,p);b=resolve_edge(net,p.destination,p)
    for eid in p.via_edge_ids:resolve_edge(net,eid,p)
    rate=p.rate_vph
    if p.vehicle_count is None and rate is None:
        from .traffic_calibration import calibrate
        targets=[a,*[resolve_edge(net,eid,p) for eid in p.via_edge_ids],b]
        path=[]
        for origin,destination in zip(targets,targets[1:]):
            segment=net.getShortestPath(origin,destination,vClass=p.vehicle_class)[0]
            if not segment:raise ValueError('指定起终点或途经道路不可达')
            path.extend(e.getID() for e in (segment if not path else segment[1:]))
        calibration=await calibrate(p,net,[path],run,runtime)
        rate=calibration['rates'][p.traffic_level]
    root=demand_root(p);times=departures(p,net,rng,rate=rate)
    for i,time in enumerate(times):add_trip(root,time,a.getID(),b.getID(),i,p.via_edge_ids)
    return write(run.directory/'demand.trips.xml',root),{'origin':a.getID(),'destination':b.getID(),'requested_departures':len(times)}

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
            times=departures(p,net,rng,begin,end,count=count)
        for time in times:add_trip(root,time,a.getID(),b.getID(),index);index+=1
        records.append({'row':row_number,'origin':a.getID(),'destination':b.getID(),'vehicles':len(times)})
    root[:]=[root[0]]+sorted(list(root)[1:],key=lambda e:float(e.get('depart')))
    return write(run.directory/'demand.trips.xml',root),{'input_records':len(rows),'mapped_records':records,'expected_exact_count':index}

async def taz_od(p,net,run,runtime,rng):
    from .traffic_zones import build_zones
    zones=build_zones(file_for(p,'zones'),net,p)
    zone_ids={t.get('id') for t in zones.findall('taz')}
    taz=write(run.directory/'districts.taz.xml',zones)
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
    matrix=write(run.directory/'od.tazrelation.xml',relations);trips=run.directory/'demand.trips.xml'
    await native([find_binary('od2trips',runtime.sumo_home),'--taz-files',taz,'--tazrelation-files',matrix,
        '--vtype','traffic_type','--seed',p.seed,'--scale',p.scale,'-o',trips],run)
    root=xml(trips);root.insert(0,demand_root(p)[0]);write(trips,root)
    generated=len(root.findall('trip'))
    if p.scale==1 and generated!=expected:raise ValueError('od2trips 输出数量与矩阵不符')
    return trips,{'zones':len(zone_ids),'matrix_vehicles':expected,'expected_exact_count':generated,'scale':p.scale}

async def turn_ratio(p,net,run,runtime,rng):
    source=file_for(p,'turns');turns=ET.Element('turns');groups=defaultdict(float);seen=set()
    if is_xml(source):
        root=xml(source);rows=[{**w.attrib,'from_edge':r.get('from'),'to_edge':r.get('to'),'probability':r.get('probability')}
            for w in root.findall('interval') for r in w.findall('edgeRelation')]
    else:rows=table(source)
    if not rows:raise ValueError('转向比例文件没有记录')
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
        if row.get('vehicle_count') is not None:times=departures(p,net,rng,begin,end,count=number(row['vehicle_count'],'车辆数',integer=True))
        else:
            require(row,['rate_vph']);times=departures(p,net,rng,begin,end,rate=number(row['rate_vph'],'入口流率',positive=True))
        # Use explicit departures so route construction cannot silently alter the requested quantity.
        for time in times:
            ET.SubElement(flows,'flow',id='inflow_'+str(count),**{'from':a.getID(),'begin':str(time),'end':str(min(end,time+.001)),'number':'1','type':'traffic_type'});count+=1
    sinks=[e.getID() for e in allowed_edges(net,p) if e.is_fringe(e._outgoing)]
    if not sinks:raise ValueError('未找到合法出口道路')
    generated=run.directory/'turn.rou.xml'
    await native([find_binary('jtrrouter',runtime.sumo_home),'-n',p.source_file,'-r',write(run.directory/'inflows.xml',flows),
        '-t',write(run.directory/'turns.xml',turns),'--sink-edges',','.join(sinks),'--seed',p.seed,'-o',generated],run)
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
    trace=run.directory/'gps.trace';mapping={};lines=[]
    for index,(vehicle,points) in enumerate(sorted(groups.items())):
        points.sort();times=[a[0] for a in points]
        if len(points)<2 or len(set(times))!=len(times):raise ValueError('每辆车至少需要两个不同时间的轨迹点')
        if not p.begin<=times[0]<p.end or times[-1]>p.end:raise ValueError('轨迹时间超出生成时段')
        tid='gps_'+str(index);mapping[tid]=(vehicle,times[0]);lines.append(tid+': '+' '.join(f'{x},{y}' for t,x,y in points))
    trace.write_text('\n'.join(lines)+'\n',encoding='utf-8');matched=run.directory/'matched.rou.xml'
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
    return write(run.directory/'gps.vehicles.xml',root),{'input_vehicles':len(mapping),'expected_exact_count':len(mapping),
        'mapping':{tid:{'source_id':name,'depart':depart} for tid,(name,depart) in mapping.items()},'fill_gaps_m':p.gps_fill_gaps_m,
        'accuracy':'not_measured_without_ground_truth'}

async def detector(p,net,run,runtime,rng):
    from .traffic_detector import build_detector_demand
    return await build_detector_demand(p,net,run,runtime,rng)

BUILDERS={'random':random_demand,'od_pair':od_pair,'geo_od':geo_od,'taz_od':taz_od,'turn_ratio':turn_ratio,'detector':detector,'gps':gps}
