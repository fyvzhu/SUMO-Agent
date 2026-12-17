"""Count-based reconstruction: city candidate-route fitting or detector flow routing."""
from collections import defaultdict
from heapq import heappop, heappush
import xml.etree.ElementTree as ET

from backend.infrastructure.logging import logger
from .network_topology import demand_boundaries, reverse_graph
from .traffic_io import interval,is_xml,number,require,table,write,xml
from .traffic_common import demand_root,native,random_pool,resolve_edge,tool
from .environment import find_binary


def _nearest_links(graph, starts, costs, stops=()):
    """Multi-source shortest paths. Store one pointer per edge, not whole routes."""
    links, times, queue = {}, {}, []
    for start in starts:
        times[start] = costs[start]
        links[start] = None
        heappush(queue, (times[start], start))
    while queue:
        elapsed, edge = heappop(queue)
        if elapsed != times[edge] or edge in stops:
            continue
        for target in graph[edge]:
            arrival = elapsed + costs[target]
            if arrival < times.get(target, float('inf')):
                links[target] = edge
                times[target] = arrival
                heappush(queue, (arrival, target))
    return links


def _chain(links, edge):
    while (edge := links.get(edge)) is not None:
        yield edge


def _coverage_routes(net, vehicle, observed, targets, missing):
    """Route through missed detectors using only permitted directed turns."""
    if not targets:
        return
    edges = {e.getID(): e for e in net.getEdges() if e.allows(vehicle) and not e.getID().startswith(':')}
    graph = {eid: {o.getID() for o in e.getAllowedOutgoing(vehicle) if o.getID() in edges}
             for eid, e in edges.items()}
    reverse = reverse_graph(graph)
    costs = {eid: e.getLength() / max(e.getSpeed(), 0.01) for eid, e in edges.items()}
    entries, exits = demand_boundaries(net, vehicle)
    # Give routeSampler an independent option where possible: if the only
    # route through A also goes through B, its count is capped by B's demand.
    upstream = _nearest_links(graph, entries, costs, observed)
    downstream = _nearest_links(reverse, exits, costs, observed)
    fallback = None
    for edge in sorted(targets):
        before = list(_chain(upstream, edge))
        after = list(_chain(downstream, edge))
        if set(before).intersection(after):
            # Avoid circling back across the approach to this detector.
            blocked = observed.union(before)
            after = list(_chain(_nearest_links(reverse, exits, costs, blocked), edge))
        if (not before and reverse[edge] and edge not in entries) or (not after and graph[edge] and edge not in exits):
            if edge not in missing:
                continue
            if fallback is None:
                fallback = _nearest_links(graph, entries, costs), _nearest_links(reverse, exits, costs)
            before = list(_chain(fallback[0], edge))
            after = list(_chain(fallback[1], edge))
        # A legal source/sink without a matching fringe label can serve
        # as an endpoint. Never fabricate a single-edge observation.
        path = [*reversed(before), edge, *after]
        if len(path) > 1 and len(path) == len(set(path)):
            yield path


async def build_detector_demand(p,net,run,runtime,rng):
    from .traffic_methods import file_for
    mappings={}
    if 'detectors' in p.input_files:
        source=file_for(p,'detectors')
        rows=([{'detector_id':r.get('id'),'lane_id':r.get('lane'),'pos_m':r.get('pos')} for r in xml(source).findall('detectorDefinition')]
            if is_xml(source) else table(source))
        lane_to_edge={l.getID():e for e in net.getEdges() for l in e.getLanes()}
        for row in rows:
            require(row,['detector_id','lane_id','pos_m'])
            if row['detector_id'] in mappings or row['lane_id'] not in lane_to_edge:raise ValueError('检测器重复或车道不存在')
            edge=lane_to_edge[row['lane_id']]
            if p.engine=='dfrouter':
                if not any(net.getLane(row['lane_id']).allows(vclass) for vclass in ('passenger','truck')):
                    raise ValueError('dfrouter 检测器车道不允许乘用车或货车')
            else:resolve_edge(net,edge.getID(),p)
            if row.get('edge_id') and row['edge_id']!=edge.getID():raise ValueError('检测器车道与 Edge 不一致')
            pos=number(row['pos_m'],'检测器位置')
            if not 0<=pos<=net.getLane(row['lane_id']).getLength():raise ValueError('检测器位置超出车道')
            mappings[row['detector_id']]={**row,'edge_id':edge.getID(),'pos_m':pos}
    if p.engine=='dfrouter':
        if p.vehicle_class in {'bus','bicycle'}:raise ValueError('dfrouter 按原生 PKW/LKW 数据生成乘用车和货车；bus/bicycle 请使用 route_sampler')
        if not mappings:raise ValueError('dfrouter 必须提供检测器映射')
        detectors=ET.Element('detectors')
        for name,row in mappings.items():ET.SubElement(detectors,'detectorDefinition',id=name,lane=row['lane_id'],pos=str(row['pos_m']))
        raw=file_for(p,'counts');rows=table(raw);measure=run.directory/'measures.csv'
        require(rows[0],['Detector','Time','qPKW','qLKW','vPKW','vLKW'])
        for row in rows:
            require(row,['Detector','Time','qPKW','qLKW','vPKW','vLKW'])
            if row['Detector'] not in mappings:raise ValueError('测量引用未知检测器')
            time=number(row['Time'],'分钟时间')*60
            if not p.begin<=time<p.end:raise ValueError('检测器分钟时间超出生成时段')
            for key in ('qPKW','qLKW'):number(row[key],key,integer=True)
            lane=net.getLane(mappings[row['Detector']]['lane_id'])
            if any(number(row[key],key,integer=True)>0 and not lane.allows(vclass)
                    for key,vclass in (('qPKW','passenger'),('qLKW','truck'))):
                raise ValueError('检测器记录的车型不允许在映射车道通行')
            for key in ('vPKW','vLKW'):
                if number(row[key],key)<0:raise ValueError('速度不能为负')
        import csv
        with measure.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=['Detector','Time','qPKW','qLKW','vPKW','vLKW'],delimiter=';');writer.writeheader();writer.writerows(rows)
        routes=run.directory/'detector.routes.xml';emitters=run.directory/'detector.emitters.xml'
        await native([find_binary('dfrouter',runtime.sumo_home),'-n',p.source_file,'-d',write(run.directory/'detectors.xml',detectors),
            '-f',measure,'--routes-output',routes,'--emitters-output',emitters,'--detector-output',run.directory/'classified.xml',
            '--begin',p.begin,'--end',p.end,'--vtype'],run)
        root=demand_root(p)
        for file in (routes,emitters):
            if not file.is_file():raise ValueError('dfrouter 未生成完整路线和发车文件')
            for child in xml(file):
                if child.tag=='vType' and child.get('id') in {'PKW','LKW'}:
                    child.set('vClass',{'PKW':'passenger','LKW':'truck'}[child.get('id')])
                if child.tag in {'route','routeDistribution','vehicle','flow','vType'}:root.append(child)
        if not root.findall('vehicle') and not root.findall('flow'):raise ValueError('dfrouter 没有生成车辆')
        return write(run.directory/'dfrouter.merged.xml',root),{'engine':'dfrouter','time_unit':'minutes','mapping_count':len(mappings),'fit_scope':'route_level_only'}
    source=file_for(p,'counts');counts=ET.Element('data');raw_rows=[]
    if is_xml(source):
        for window in xml(source).findall('interval'):
            for edge in window.findall('edge'):
                require(edge.attrib,['id','count']);raw_rows.append({**window.attrib,'edge_id':edge.get('id'),'count':edge.get('count')})
    else:raw_rows=table(source)
    totals=defaultdict(int);observed_lanes=defaultdict(set);seen_samples=set();direct_edges=set()
    for row in raw_rows:
        require(row,['count']);begin,end=interval(row,p)
        if row.get('detector_id'):
            mapping=mappings.get(row['detector_id'])
            if mapping is None:raise ValueError('检测器计数缺少位置映射')
            edge=mapping['edge_id'];sample=(mapping['lane_id'],begin,end)
            if sample in seen_samples:raise ValueError('同一车道和时段存在重复检测器计数，不能直接求和')
            seen_samples.add(sample);observed_lanes[(edge,begin,end)].add(mapping['lane_id'])
        else:
            require(row,['edge_id'])
            edge = resolve_edge(net, row['edge_id'], p).getID()
            sample = (edge, begin, end)
            if sample in direct_edges:raise ValueError('道路时段计数重复')
            direct_edges.add(sample)
        totals[(edge,begin,end)]+=number(row['count'],'计数',integer=True)
    if not totals:raise ValueError('没有检测器计数')
    for (edge,begin,end),lanes in observed_lanes.items():
        if (edge,begin,end) in direct_edges:raise ValueError('同一道路时段不能混合断面计数和车道计数')
        expected={l.getID() for l in net.getEdge(edge).getLanes() if l.allows(p.vehicle_class)}
        if lanes!=expected:raise ValueError('检测器没有覆盖该方向全部可用车道，不能当作整断面流量')
    windows=defaultdict(list)
    for (edge,begin,end),count in totals.items():windows[(begin,end)].append((edge,count))
    periods=sorted(windows)
    if any(end>next_begin for (begin,end),(next_begin,next_end) in zip(periods,periods[1:])):
        raise ValueError('检测器观测时间窗不能相互重叠')
    for (begin,end),values in sorted(windows.items()):
        window=ET.SubElement(counts,'interval',begin=str(begin),end=str(end))
        for edge,count in values:ET.SubElement(window,'edge',id=edge,count=str(count))
    write(run.directory/'counts.xml',counts)
    if 'route_pool' in p.input_files:
        raw=xml(file_for(p,'route_pool'));pool=demand_root(p)
        for route in raw.iter('route'):
            ids=route.get('edges','').split()
            if not ids:continue
            for edge in ids:resolve_edge(net,edge,p)
            for a,b in zip(ids,ids[1:]):
                if net.getEdge(b) not in net.getEdge(a).getOutgoing():raise ValueError('候选路线不连续')
            ET.SubElement(pool,'route',id='pool_'+str(len(pool)),edges=' '.join(ids))
        if not pool.findall('route'):raise ValueError('候选路线池没有路线')
    else:
        paths=await random_pool(p,net,run,runtime,size=500);pool=demand_root(p)
        for index,path in enumerate(paths):ET.SubElement(pool,'route',id='pool_'+str(index),edges=' '.join(path))
    supported={edge for route in pool.findall('route') for edge in route.get('edges').split()}
    required = {edge for (edge, _, _), count in totals.items() if count > 0}
    missing = required - supported
    logger.info('[检测器匹配] {} 个时段共 {} 条记录，初始候选路线 {} 条，覆盖正流量道路 {}/{} 条。',
                len(periods), len(totals), len(pool.findall('route')), len(required)-len(missing), len(required))
    added = 0
    if 'route_pool' not in p.input_files:
        observed = {edge for edge, _, _ in totals}
        independent = {matched[0] for path in paths
                       if len(matched := [edge for edge in path if edge in observed]) == 1}
        targets = required - independent
        for path in _coverage_routes(net, p.vehicle_class, observed, targets, missing):
            ET.SubElement(pool, 'route', id='through_' + str(added), edges=' '.join(path))
            added += 1
            supported.update(path)
        logger.info('[检测器补路] 按允许转向补充 {} 条路线，原缺失道路 {}，补充后仍缺 {} 条。',
                    added, sorted(missing)[:10], len(required - supported))
    if required - supported:
        absent = sorted(required - supported)
        raise ValueError(f'候选路线池未覆盖 {len(absent)} 条正流量道路（{"、".join(absent[:5])}），请补充候选路线。')
    generated=run.directory/'sampled.rou.xml';root=demand_root(p);reports=[]
    pool_file=write(run.directory/'pool.rou.xml',pool)
    # A global begin can split/shift real observation bins. Sample each exact
    # window independently and merge explicit vehicles chronologically.
    for index,(begin,end) in enumerate(periods):
        counts=ET.Element('data');window=ET.SubElement(counts,'interval',begin=str(begin),end=str(end))
        for edge,count in windows[(begin,end)]:ET.SubElement(window,'edge',id=edge,count=str(count))
        input_counts=write(run.directory/f'counts_{index}.xml',counts)
        mismatch=run.directory/f'mismatch_{index}.xml';sampled=run.directory/f'sampled_{index}.rou.xml'
        await native(tool(runtime,'routeSampler.py')+['-r',str(pool_file),'-d',str(input_counts),
            '--edgedata-attribute','count','--seed',str(p.seed),'--interval',str(end-begin),
            '--begin',str(begin),'--end',str(end),'--prefix',f'bin{index}_','--mismatch-output',str(mismatch),'-o',str(sampled)],run)
        for vehicle in xml(sampled).findall('vehicle'):
            if not begin<=number(vehicle.get('depart'),'出发时间')<end:raise ValueError('采样车辆超出观测时间窗')
            vehicle.set('type','traffic_type');root.append(vehicle)
        reports.append({'begin':begin,'end':end,'mismatch':mismatch.read_text(encoding='utf-8') if mismatch.is_file() else ''})
    if not root.findall('vehicle') and any(totals.values()):raise ValueError('routeSampler 没有生成车辆')
    write(generated,root)
    return generated,{'engine':'route_sampler','observations':len(totals),'added_routes':added,'fit_scope':'route_level_only','windows':reports}
