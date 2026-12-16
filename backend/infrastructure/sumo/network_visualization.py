"""Deterministic read-only geometry; Canvas and PNG export share this payload."""
import asyncio,json,math
from pathlib import Path
from backend.infrastructure.logging import logger
from backend.skill_runtime.models import SkillResult
from .network_query import NetworkCatalog,_shape,_number


def _edge(catalog,eid):
    row=catalog._edge_record(eid,details=True)
    shape=row['geometry_xy']
    if not shape:
        shape=[[float(catalog.nodes[n].get('x')),float(catalog.nodes[n].get('y'))]
               for n in (row['from'],row['to']) if n in catalog.nodes]
    return {'id':eid,'name':row['name'],'from':row['from'],'to':row['to'],'shape':shape,
        'num_lanes':row['num_lanes'],'speed_kmh':row['speed_kmh'],'length_m':row['length_m'],
        'lanes':[{'id':l['lane_id'],'shape':l['geometry_xy'],'speed_kmh':l['speed_kmh'],
            'width_m':l['width_m'] or 3.2,'allow':l['allow'],'disallow':l['disallow']} for l in row['lanes']]}


def _network(catalog):
    return {'edges':[_edge(catalog,eid) for eid in catalog.edges],
        'junctions':[{'id':id_,'x':float(n.get('x')),'y':float(n.get('y'))}
            for id_,n in catalog.nodes.items() if not id_.startswith(':')],
        'connections':[{'from_edge':c.get('from'),'to_edge':c.get('to'),
            'direction':c.get('dir'),'priority':c.get('state'),'from_lane':c.get('fromLane'),'to_lane':c.get('toLane'),'via':c.get('via'),
            'shape':_shape(catalog.lanes[c.get('via')].get('shape')) if c.get('via') in catalog.lanes else []}
            for c in catalog._connections if c.get('from') in catalog.edges and c.get('to') in catalog.edges]}


def _bounds(edges):
    points=[p for e in edges for p in e['shape'] if len(p)==2 and all(math.isfinite(v) for v in p)]
    if not points:raise ValueError('该路网没有可显示的有限道路几何。')
    return [min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)]


def _align(before,after):
    a={j['id']:j for j in before['junctions']};b={j['id']:j for j in after['junctions']}
    pairs=[(a[k],b[k]) for k in a.keys() & b.keys()]
    if len(pairs)<2:return False
    dx=pairs[0][1]['x']-pairs[0][0]['x'];dy=pairs[0][1]['y']-pairs[0][0]['y']
    if any(math.hypot(q['x']-p['x']-dx,q['y']-p['y']-dy)>.05 for p,q in pairs):return False
    for e in before['edges']:
        for shape in [e['shape'],*[l['shape'] for l in e['lanes']]]:
            for point in shape:point[0]+=dx;point[1]+=dy
    for c in before['connections']:
        for point in c['shape']:point[0]+=dx;point[1]+=dy
    for j in before['junctions']:j['x']+=dx;j['y']+=dy
    return True


def _changes(before,after):
    a={e['id']:e for e in before['edges']};b={e['id']:e for e in after['edges']}
    def signature(e):return json.dumps(e,sort_keys=True,ensure_ascii=False)
    def keys(net):return {(c['from_edge'],c['to_edge'],c['from_lane'],c['to_lane']) for c in net['connections']}
    def rules(net):
        return {(c['from_edge'],c['to_edge'],c['from_lane'],c['to_lane']):(c.get('direction'),c.get('priority')) for c in net['connections']}
    left,right=rules(before),rules(after)
    return {'changed_rules': sorted(k for k in left.keys() & right.keys() if left[k]!=right[k]),
        'added_edges':sorted(b.keys()-a.keys()),'deleted_edges':sorted(a.keys()-b.keys()),
        'changed_edges':{k:{'before':a[k],'after':b[k]} for k in sorted(a.keys() & b.keys()) if signature(a[k])!=signature(b[k])},
        'added_connections':sorted(keys(after)-keys(before)), 'deleted_connections':sorted(keys(before)-keys(after))}


def _background(path):
    if not path:return []
    from .real_network import _xml_root
    root=_xml_root(Path(path).read_bytes(),'背景')
    polygons=[{'id':p.get('id'),'kind':'polygon','shape':_shape(p.get('shape')),'color':p.get('color','0.7,0.8,0.7'),
        'fill':p.get('fill','false') in {'1','true'},'layer':_number(p.get('layer')) or -1}
        for p in root.findall('poly')]
    pois=[{'id':p.get('id'),'kind':'poi','shape':[[float(p.get('x')),float(p.get('y'))]],
        'color':p.get('color','0.5,0.5,0.5'),'layer':_number(p.get('layer')) or 1} for p in root.findall('poi') if _number(p.get('x')) is not None and _number(p.get('y')) is not None]
    return sorted(polygons+pois,key=lambda p:p['layer'])


def build_view(parameters):
    catalog=NetworkCatalog(Path(parameters.source_file),Path(parameters.osm_file) if parameters.osm_file else None)
    if parameters.name_overlay:catalog.apply_name_overlay(parameters.name_overlay)
    if parameters.expected_source_sha256 and catalog.source_sha256!=parameters.expected_source_sha256:
        raise ValueError('路网版本已变化，请重新查询并确认修改目标。')
    missing=set(parameters.edge_ids)-catalog.edges.keys()
    lanes=set(parameters.lane_ids)-catalog.lanes.keys()
    junctions=set(parameters.junction_ids)-catalog.nodes.keys()
    if missing or lanes or junctions:raise ValueError('预览目标编号不存在：'+','.join(sorted(missing|lanes|junctions)))
    selected=set(parameters.edge_ids)|{catalog._lane_edges[lid] for lid in parameters.lane_ids}
    if parameters.target_bbox is not None:
        from .network_edit import _intersects_rectangle
        selected.update(eid for eid, edge in catalog.edges.items()
            if _intersects_rectangle(_shape(edge.find('lane').get('shape', '')), parameters.target_bbox))
    network=_network(catalog)
    result={**network,'source_sha256':catalog.source_sha256,'coordinate_system':'sumo_xy',
        'selected_edges':sorted(selected),'selected_lanes':parameters.lane_ids,'selected_junctions':parameters.junction_ids,
        'background':_background(parameters.background_file),'overlay_compatible':True}
    if parameters.operation=='diff':
        if not parameters.other_file:raise ValueError('对比预览需要原版本路网。')
        other=NetworkCatalog(Path(parameters.other_file));before=_network(other)
        result['overlay_compatible']=_align(before,network)
        result['before']=before;result['before_sha256']=other.source_sha256
        result['changes']=_changes(before,network)
    result['bounds']=_bounds(network['edges']+(result.get('before',{}).get('edges',[]) if result['overlay_compatible'] else []))
    logger.info('[路网可视化] 已生成{}数据，道路 {} 条，选中 {} 条，关联变化 {} 条。',
                '版本对比' if 'changes' in result else '预览', len(network['edges']),len(selected),len(result.get('related_edges', [])))
    logger.debug('Network visualization operation={} source_sha256={} edges={} selected={}',
        parameters.operation,catalog.source_sha256,len(network['edges']),len(selected))
    return result


async def visualization_skill(parameters,output_dir,runtime,version,progress,**options):
    return SkillResult({}, {'result':await asyncio.to_thread(build_view,parameters)})
