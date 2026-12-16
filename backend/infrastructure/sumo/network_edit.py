"""Apply scoped PlainXML edits, rebuild through SUMO, then publish atomically."""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.infrastructure.logging import logger
from backend.skill_runtime.edit_models import EditParameters
from backend.skill_runtime.operation_labels import EDIT_LABELS
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.output import OutputRun
from .environment import find_binary
from .process_runner import run_process


def _read(path):
    data = Path(path).read_bytes()
    # Reject declarations at parser level, including UTF-16 encoded XML.
    from xml.parsers import expat
    parser = expat.ParserCreate()
    def reject(*args):
        raise ValueError('Network XML cannot contain DTD or entities')
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.Parse(data,True)
    return data, ET.fromstring(data)


def _edges(root):
    return {e.get('id'): e for e in root.findall('edge')
            if e.get('function') != 'internal' and not e.get('id', '').startswith(':')}


def _snapshot(root):
    return {'edges': {id_: {'attributes': dict(e.attrib), 'lanes': [dict(l.attrib) for l in e.findall('lane')],
                           'parameters': [dict(p.attrib) for p in e.findall('param')]}
                      for id_, e in _edges(root).items()},
            'connections': sorted((c.get('from'), c.get('to'), c.get('fromLane'), c.get('toLane'))
                for c in root.findall('connection') if not c.get('from', '').startswith(':')),
            'tls_ids': sorted({t.get('id') for t in root.findall('tlLogic')})}


def _diff(before, after):
    a, b = before['edges'], after['edges']
    changed = sorted(id_ for id_ in a.keys() & b.keys() if a[id_] != b[id_])
    old_connections, new_connections = set(before['connections']), set(after['connections'])
    return {'added_edges': sorted(b.keys()-a.keys()), 'deleted_edges': sorted(a.keys()-b.keys()),
        'changed_edges': {id_: {'before': a[id_], 'after': b[id_]} for id_ in changed},
        'added_connections': sorted(new_connections-old_connections),
        'deleted_connections': sorted(old_connections-new_connections),
        'tls_ids_before': before['tls_ids'], 'tls_ids_after': after['tls_ids']}


def _resolve(parameters, root):
    edges = _edges(root)
    lanes = {lane.get('id'): (edge_id, int(lane.get('index'))) for edge_id, edge in edges.items() for lane in edge.findall('lane')}
    nodes = {n.get('id'): n for n in root.findall('junction') if n.get('type') != 'internal'}
    for field in ('edge_ids', 'keep_edge_ids', 'crop_edge_ids'):
        unknown = set(getattr(parameters, field)) - edges.keys()
        if unknown:
            raise ValueError(f'Unknown exact {field}: {sorted(unknown)}')
    if set(parameters.lane_ids) - lanes.keys():
        raise ValueError(f'Unknown exact lane IDs: {sorted(set(parameters.lane_ids)-lanes.keys())}')
    for edit in parameters.connections:
        if edit.from_edge not in edges or edit.to_edge not in edges:
            raise ValueError('Connection references an unknown edge')
        if edges[edit.from_edge].get('to') != edges[edit.to_edge].get('from'):
            raise ValueError('Connection endpoints do not share a junction')
        if edit.from_lane >= len(edges[edit.from_edge].findall('lane')) or edit.to_lane >= len(edges[edit.to_edge].findall('lane')):
            raise ValueError('Connection references an unknown lane index')
    if parameters.operation == 'set_oneway':
        selected = [edges[id_] for id_ in parameters.edge_ids]
        physical = {frozenset((e.get('from'), e.get('to'))) for e in selected}
        for pair in physical:
            members = [e for e in selected if frozenset((e.get('from'),e.get('to'))) == pair]
            retained = [e for e in members if e.get('id') in parameters.keep_edge_ids]
            orientations = {(e.get('from'),e.get('to')) for e in members}
            keep_directions = {(e.get('from'),e.get('to')) for e in retained}
            if len(orientations)!=2 or len(keep_directions)!=1 or not any(e not in retained for e in members):
                raise ValueError('Each selected physical segment needs both directions and exactly one retained direction')
    if new := parameters.new_edge:
        if new.from_junction not in nodes or new.to_junction not in nodes:
            raise ValueError('New edge endpoints must be existing junction IDs')
        for id_ in [new.id] + (['-' + new.id] if new.bidirectional else []):
            if id_ in edges:
                raise ValueError(f'New edge ID already exists: {id_}')
    return edges, lanes, nodes


def _change_attributes(parameters, source, candidate):
    # These edits require no junction or signal reconstruction. In particular,
    # netconvert would re-evaluate right of way from speeds and lane counts.
    from copy import deepcopy
    edited = deepcopy(source)
    edges, lanes, _ = _resolve(parameters, edited)
    selected = set(parameters.edge_ids) | {lanes[k][0] for k in parameters.lane_ids}
    for eid in selected:
        for lane in edges[eid].findall('lane'):
            if eid not in parameters.edge_ids and lane.get('id') not in parameters.lane_ids:
                continue
            if parameters.operation == 'set_speed':
                lane.set('speed', str(parameters.speed_kmh/3.6))
            else:
                lane.attrib.pop('allow',None)
                lane.attrib.pop('disallow',None)
                attr = 'allow' if parameters.allow is not None else 'disallow'
                lane.set(attr,' '.join(getattr(parameters,attr)))
    ET.ElementTree(edited).write(candidate,encoding='utf-8',xml_declaration=True)
    logger.info('[属性修改] 已完成{}，涉及 {} 条道路，保留原路口与信号方案。', EDIT_LABELS[parameters.operation], len(selected))
    return dict(operation=parameters.operation, edge_ids=sorted(selected),
                lane_ids=parameters.lane_ids, rebuilt_junction_ids=[], rebuilt_tls_ids=[])


def _connection_key(element):
    return (element.get('from'), element.get('to'), element.get('fromLane'), element.get('toLane'))


def _intersects_rectangle(points,bbox):
    west,south,east,north=bbox
    if any(west<=x<=east and south<=y<=north for x,y in points):
        return True
    for (x,y),(xx,yy) in zip(points,points[1:]):
        low,high=0.,1.
        for p,q in ((x-xx,x-west),(xx-x,east-x),(y-yy,y-south),(yy-y,north-y)):
            if p==0:
                if q<0: break
            elif p<0: low=max(low,q/p)
            else: high=min(high,q/p)
            if low>high: break
        else:
            if low<=high:return True
    return False


def _lane_connections(root, edges, connections, selected, count, turn=None, signals=False):
    """Keep explicit movements. Reassign only endpoints on lanes that disappear."""
    original = _edges(root)
    existing = {_connection_key(x): x for x in root.findall('connection')}
    seen = set()
    for link in list(connections.findall('connection')):
        for road, lane in [('from','fromLane'),('to','toLane')]:
            if link.get(road) in selected and int(link.get(lane,'0')) >= count:
                link.set(lane, str(count-1))
        key = _connection_key(link)
        if key in seen:
            connections.remove(link)
        seen.add(key)
    for eid in sorted(selected):
        old = len(original[eid].findall('lane'))
        if count <= old:
            continue
        # SUMO numbers lanes from the right. Preserve the inner lane's existing
        # left turn, and share its straight movement with the new lane(s).
        for endpoint, lane in [('from','fromLane'), ('to','toLane')]:
            near = [x for x in connections.findall('connection')
                    if x.get(endpoint)==eid and x.get(lane)==str(old-1)]
            straight = [x for x in near if _connection_key(x) in existing
                        and existing[_connection_key(x)].get('dir') == 's']
            if turn and endpoint == 'from':
                allowed = {'left':'lL','right':'rR','straight':'s'}[turn]
                near = [x for x in connections.findall('connection') if x.get('from')==eid
                        and _connection_key(x) in existing and existing[_connection_key(x)].get('dir') in allowed]
                straight = near[-1:] if turn!='right' else near[:1]
                if not near and not signals:
                    raise ValueError('指定的新增车道没有可用的转向连接。')
            if not near:
                continue
            for index in range(old,count):
                for link in straight or near:
                    attrs = dict(link.attrib)
                    attrs[lane] = str(index)
                    new = ET.Element('connection',attrs)
                    if _connection_key(new) not in seen:
                        connections.append(new)
                        seen.add(_connection_key(new))
    if signals:
        return
    # Lane count breaks ties in SUMO's default right-of-way heuristic. Preserve
    # existing major approaches during reconstruction, then restore edge metadata.
    nodes = {original[k].get('to') for k in selected}
    priorities = {}
    for j in root.findall('junction'):
        if j.get('id') not in nodes or j.get('type') != 'priority':
            continue
        incoming = {k for k,e in original.items() if e.get('to') == j.get('id')}
        main = {key[0] for key,x in existing.items() if key[0] in incoming and x.get('state')=='M'}
        if len(main)==2 and len(incoming)>2:
            high = max(int(edges[k].get('priority','0')) for k in incoming)+1
            for k in main:
                priorities[k] = original[k].get('priority')
                edges[k].set('priority',str(high))
    return priorities


def _check_lanes(before, after, selected, count):
    a,b = _edges(before),_edges(after)
    if a.keys()!=b.keys() or any(len(e.findall('lane'))!=(count if k in selected else len(a[k].findall('lane'))) for k,e in b.items()):
        raise ValueError('车道数量变化超出指定范围，未发布修改。')
    def links(net):
        return {_connection_key(c):c for c in net.findall('connection')
                if c.get('from') in a and c.get('to') in a}
    old,new = links(before),links(after)
    expected = set()
    for key,link in old.items():
        start,end,i,j = key
        updated = (start,end,str(min(int(i),count-1)) if start in selected else i,
                   str(min(int(j),count-1)) if end in selected else j)
        expected.add(updated)
        if updated not in new or new[updated].get('dir') != link.get('dir'):
            raise ValueError(f'原转向 {start} → {end} 无法保留，未发布修改。')
        if not {start,end} & selected and new[key].get('state')!=link.get('state'):
            raise ValueError(f'关联道路 {start} → {end} 的通行优先关系发生变化，未发布修改。')
    old_pairs = {k[:2] for k in old}
    for key in new.keys()-expected:
        start,end,i,j = key
        if key[:2] not in old_pairs or not (
                start in selected and int(i)>=len(a[start].findall('lane')) or
                end in selected and int(j)>=len(a[end].findall('lane'))):
            raise ValueError(f'检测到未授权连接 {start} → {end}，未发布修改。')
    logger.info('[连接核对] {} 条目标道路通过范围检查，保留 {} 条连接，新增 {} 条。', len(selected),len(expected),len(new.keys()-expected))


def _apply(parameters, source_root, plain_edges, plain_nodes, connections, tls):
    original, lanes, nodes = _resolve(parameters, source_root)
    edges = {e.get('id'): e for e in plain_edges.findall('edge')}
    selected = set(parameters.edge_ids)
    selected.update(lanes[id_][0] for id_ in parameters.lane_ids)
    affected_nodes, removed = set(), set()
    operation = parameters.operation
    resolved = {'operation': operation, 'edge_ids': sorted(selected), 'lane_ids': list(parameters.lane_ids),
                'connections': [c.model_dump() for c in parameters.connections]}
    if operation == 'set_lane_count':
        for id_ in selected:
            edge = edges[id_]
            edge.set('numLanes', str(parameters.num_lanes))
            for lane in list(edge.findall('lane')):
                if int(lane.get('index')) >= parameters.num_lanes:
                    edge.remove(lane)
            affected_nodes.update((edge.get('from'), edge.get('to')))
    elif operation in {'delete_edges', 'set_oneway', 'crop'}:
        removed = selected if operation == 'delete_edges' else selected - set(parameters.keep_edge_ids)
        if operation == 'crop':
            keep = set(parameters.crop_edge_ids)
            if parameters.bbox is not None:
                west, south, east, north = parameters.bbox
                for id_, edge in original.items():
                    points = [tuple(map(float, p.split(',')[:2])) for p in edge.find('lane').get('shape', '').split()]
                    # Bbox cropping keeps complete edges whose geometry intersects its envelope.
                    if _intersects_rectangle(points,parameters.bbox):
                        keep.add(id_)
            if not keep:
                raise ValueError('crop selection contains no edges')
            removed = set(edges) - keep
            resolved['kept_edge_ids'] = sorted(keep)
        if len(removed) == len(edges):
            raise ValueError('Edit cannot remove every edge')
        for id_ in removed:
            edge = edges[id_]
            affected_nodes.update((edge.get('from'), edge.get('to')))
            plain_edges.remove(edge)
    elif operation == 'add_edge':
        new = parameters.new_edge
        points = None
        if new.shape is not None:
            points = (new.shape.split() if isinstance(new.shape, str) else [','.join(map(str, p)) for p in new.shape])
        else:
            points = [f"{nodes[id_].get('x')},{nodes[id_].get('y')}" for id_ in (new.from_junction, new.to_junction)]
        for id_, start, end, shape in [(new.id, new.from_junction, new.to_junction, points)] + (
                [('-'+new.id, new.to_junction, new.from_junction, list(reversed(points)))] if new.bidirectional else []):
            ET.SubElement(plain_edges, 'edge', id=id_, **{'from':start, 'to':end}, numLanes=str(new.num_lanes),
                speed=str(new.speed_kmh/3.6), name=new.name, shape=' '.join(shape))
            resolved.setdefault('added_edge_ids', []).append(id_)
        affected_nodes.update((new.from_junction,new.to_junction))
    elif operation == 'set_connections':
        existing = {_connection_key(c): c for c in connections.findall('connection')}
        for edit in parameters.connections:
            key = (edit.from_edge, edit.to_edge, str(edit.from_lane), str(edit.to_lane))
            if edit.action == 'delete' and key not in existing:
                raise ValueError('Cannot delete a connection that does not exist')
            if edit.action == 'add' and key in existing:
                raise ValueError('Connection already exists')
            if edit.action == 'delete':
                connections.remove(existing.pop(key))
                ET.SubElement(connections, 'delete', **dict(zip(('from','to','fromLane','toLane'), key)))
            else:
                connection = ET.SubElement(connections, 'connection', **dict(zip(('from','to','fromLane','toLane'), key)))
                existing[key] = connection
        # Rebuild this junction's signal indices while retaining its requested turns.
        affected_nodes.update(original[c.from_edge].get('to') for c in parameters.connections)

    surviving = {e.get('id'):e for e in plain_edges.findall('edge')}
    # Changing topology rebuilds turn and signal dependencies only at incident junctions.
    rebuild_turns = operation == 'add_edge'
    if operation == 'set_lane_count':
        resolved['priority_hints'] = _lane_connections(source_root, edges, connections, selected, parameters.num_lanes, parameters.new_lane_turn)
    for connection in list(connections):
        if connection.tag not in {'connection','delete'}:
            continue
        start, end = connection.get('from'), connection.get('to')
        if start not in surviving or end not in surviving or (rebuild_turns and surviving[start].get('to') in affected_nodes):
            connections.remove(connection)
    affected_tls = {c.get('tl') for c in source_root.findall('connection')
                    if c.get('tl') and c.get('from') in original and original[c.get('from')].get('to') in affected_nodes}
    if operation == 'set_lane_count':
        affected_tls.clear()
        _lane_connections(source_root, edges, tls, selected, parameters.num_lanes, parameters.new_lane_turn, signals=True)
    for element in list(tls):
        if element.tag == 'tlLogic' and element.get('id') in affected_tls:
            tls.remove(element)
        elif element.tag == 'connection' and (element.get('tl') in affected_tls or element.get('from') not in surviving or element.get('to') not in surviving):
            tls.remove(element)
    for connection in connections.findall('connection'):
        if connection.get('tl') in affected_tls:
            connection.attrib.pop('tl', None)
            connection.attrib.pop('linkIndex', None)
    for element in list(connections):
        if element.tag in {'crossing', 'walkingArea'} and element.get('node') in affected_nodes:
            references = set(element.get('edges','').split())
            if references & removed:
                connections.remove(element)
    used_nodes = {e.get(key) for e in surviving.values() for key in ('from','to')}
    for node in list(plain_nodes.findall('node')):
        if node.get('id') not in used_nodes:
            plain_nodes.remove(node)
    resolved.update(removed_edge_ids=sorted(removed), rebuilt_junction_ids=sorted(affected_nodes), rebuilt_tls_ids=sorted(affected_tls))
    return resolved


async def edit_network(parameters: EditParameters, output_dir: Path, runtime, version: str, progress=None,
                       manifest_name='manifest.json', allow_existing_output=False) -> SkillResult:
    parameters.validate_complete()
    source = Path(parameters.source_file).expanduser().resolve(strict=True)
    data, root = _read(source)
    source_hash = hashlib.sha256(data).hexdigest()
    if source_hash != parameters.source_sha256.lower():
        raise ValueError('Source SHA256 changed; resolve the network and confirm edits again')
    if root.tag != 'net':
        raise ValueError('Source must be a SUMO net XML file')
    if parameters.name_overlay:
        from .network_query import NetworkCatalog
        catalog = NetworkCatalog(source)
        catalog.apply_name_overlay(parameters.name_overlay)
        for identifier, item in parameters.name_overlay.items():
            edge = catalog.edges[identifier]
            edge.set('name',item['name'])
            if item.get('aliases'):
                ET.SubElement(edge,'param',key='alt_name',value=';'.join(item['aliases']))
        root = catalog.root
    _resolve(parameters, root)
    binary = find_binary(getattr(runtime, 'netconvert_binary', 'netconvert'), getattr(runtime, 'sumo_home', ''))
    run = OutputRun(output_dir, manifest_name, allow_existing_output)
    run.content.update(skill='network-edit-skill', skill_version=version, parameters=parameters.model_dump(mode='json'),
        parent={'source_file': str(source), 'source_sha256': source_hash}, source_sha256=source_hash, process_logs=[])
    run.save()
    target = run.directory / f'edited_network_{run.stamp}.net.xml'
    published = False
    staging = None
    async def notify(message):
        run.content['progress'] = message
        run.save()
        if progress is not None:
            await progress(message)
    phase = '读取源路网'
    async def execute(command, directory, name):
        log_file = directory / (name + '.log')
        started = time.monotonic()
        item = {'stage': name, 'command': command}
        run.content['process_logs'].append(item)
        try:
            output = await run_process(command, log_file)
            operation = '导出可编辑的道路和车道连接' if name == 'export' else '重建路口、车道连接及信号依赖'
            logger.info('[{}] netconvert 已{}，耗时 {:.2f} 秒。',
                        '修改准备' if name == 'export' else '路网重建', operation, time.monotonic()-started)
            return output
        finally:
            if log_file.exists():
                item['log'] = log_file.read_text(encoding='utf-8', errors='replace')
            run.save()
    try:
        logger.info('[路网读取] 已核对源文件版本和修改目标，准备执行{}。', EDIT_LABELS[parameters.operation])
        await notify('正在导出源路网并解析精确编辑目标')
        # SUMO's Windows PlainXML config exporter cannot write some Unicode paths.
        # Use its system temporary directory and stage publication separately.
        with tempfile.TemporaryDirectory(prefix='sumo-edit-') as temporary:
            directory = Path(temporary)
            candidate = directory/'candidate.net.xml'
            if parameters.operation in ('set_speed','set_permissions'):
                phase = '属性修改'
                run.content['resolved_edits'] = _change_attributes(parameters, root, candidate)
            else:
                snapshot = directory / 'source.net.xml'
                # Hash the exact immutable bytes passed to SUMO immediately before execution.
                if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                    raise ValueError('Source SHA256 changed before execution')
                if parameters.name_overlay:
                    ET.ElementTree(root).write(snapshot,encoding='utf-8',xml_declaration=True)
                else:
                    snapshot.write_bytes(data)
                prefix = directory / 'plain'
                phase = '导出路网 PlainXML'
                await execute([str(binary), '--sumo-net-file', str(snapshot), '--plain-output-prefix', str(prefix),
                    '--output.street-names', 'true', '--output-file', str(directory/'export.net.xml')], directory, 'export')
                paths = {kind: directory / f'plain.{kind}.xml' for kind in ('edg','nod','con','tll')}
                roots = {kind: _read(path)[1] for kind, path in paths.items()}
                phase = '属性修改'
                resolved = _apply(parameters, root, roots['edg'], roots['nod'], roots['con'], roots['tll'])
                run.content['resolved_edits'] = resolved
                if parameters.operation == 'set_lane_count':
                    targets = _edges(root)
                    first = parameters.edge_ids[0]
                    logger.info('[属性修改] 道路 {} 由 {} 车道调整为 {} 车道，本次共涉及 {} 条目标道路。',
                                first, len(targets[first].findall('lane')), parameters.num_lanes, len(parameters.edge_ids))
                else:
                    logger.info('[属性修改] 已应用{}计划，涉及 {} 个待重建路口，准备生成候选路网。',
                                EDIT_LABELS[parameters.operation], len(resolved.get('rebuilt_junction_ids', [])))
                for kind, element in roots.items():
                    ET.ElementTree(element).write(paths[kind], encoding='utf-8', xml_declaration=True)
                await notify('正在重建路口、车道连接和信号灯依赖')
                command = [str(binary), '--node-files', str(paths['nod']), '--edge-files', str(paths['edg']),
                    '--connection-files', str(paths['con']), '--tllogic-files', str(paths['tll']),
                    '--output.street-names', 'true', '--offset.disable-normalization', 'true', '--output-file', str(candidate)]
                command.append('--no-turnarounds')
                phase = '路网重建'
                await execute(command, directory, 'rebuild')
                _, candidate_root = _read(candidate)
                if parameters.operation == 'set_lane_count':
                    rebuilt = _edges(candidate_root)
                    for eid, priority in resolved.pop('priority_hints').items():
                        if priority is None:
                            rebuilt[eid].attrib.pop('priority',None)
                        else:
                            rebuilt[eid].set('priority',priority)
                    ET.ElementTree(candidate_root).write(candidate,encoding='utf-8',xml_declaration=True)
                # PlainXML keeps the existing XY geometry; retain its geographic frame.
                source_location=root.find('location')
                if source_location is not None:
                    target_location=candidate_root.find('location')
                    if target_location is None:target_location=ET.SubElement(candidate_root,'location')
                    boundary=target_location.get('convBoundary')
                    target_location.attrib.update(source_location.attrib)
                    if boundary:target_location.set('convBoundary',boundary)
                    ET.ElementTree(candidate_root).write(candidate,encoding='utf-8',xml_declaration=True)
            await notify('正在执行 SUMO 加载和路径诊断')
            from .network_processing import condition_network
            phase = '路网校验'
            processing = await condition_network(candidate, parameters.vehicle_classes,
                getattr(runtime,'sumo_home',''), netconvert_binary=getattr(runtime,'netconvert_binary','netconvert'),
                progress=progress, extract_core=False)
            phase = '修改范围核对'
            final_root = _read(candidate)[1]
            if parameters.operation == 'set_lane_count':
                _check_lanes(root, final_root, set(parameters.edge_ids), parameters.num_lanes)
            if parameters.operation in ('set_speed','set_permissions'):
                for tag in ('junction','connection','tlLogic'):
                    if [e.attrib for e in root.findall(tag)] != [e.attrib for e in final_root.findall(tag)]:
                        raise ValueError('检测到意外的路口或转向变化，未发布修改。')
            run.content['edit_diff'] = _diff(_snapshot(root), _snapshot(final_root))
            diff = run.content['edit_diff']
            logger.info('[差异分析] 道路属性或几何变化 {} 条，新增 {} 条，删除 {} 条，连接新增 {} 条、删除 {} 条。',
                        len(diff['changed_edges']), len(diff['added_edges']), len(diff['deleted_edges']),
                        len(diff['added_connections']), len(diff['deleted_connections']))
            report = processing['validation']
            run.content['processing'] = processing
            if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                raise ValueError('Source changed during editing; candidate was not published')
            phase = '保存新路网'
            tool_version = await run_process([str(binary), '--version'])
            # Hard-link publication is atomic, same-filesystem and never replaces an existing file.
            staging = run.directory / f'.edit-candidate-{uuid4().hex}'
            with staging.open('xb') as stream, candidate.open('rb') as incoming:
                shutil.copyfileobj(incoming, stream)
            os.link(staging, target)
            staging.unlink()
            staging = None
            published = True
            metadata = {**run.content, 'status':'SUCCESS', 'validated':True, 'validation':report,
                'quality_status':report['status'], 'validation_status':report['status'], **report['statistics'],
                'artifacts': {'network':target.name}, 'output_sha256': hashlib.sha256(candidate.read_bytes()).hexdigest(),
                'sumo_version': tool_version.strip().splitlines()[0], 'netconvert_binary':str(binary),
                'finished_at':datetime.now(timezone.utc).isoformat(), 'timezone':'Asia/Shanghai'}
        run.finish(metadata)
        logger.debug('Network edit completed operation={} quality={}', parameters.operation, report['status'])
        return SkillResult({'network':target, 'metadata':run.manifest_path, 'log':run.manifest_path}, metadata)
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, Exception) and not hasattr(exc, 'log_stage'):
            exc.log_stage = phase
        if staging is not None:
            staging.unlink(missing_ok=True)
        if published:
            target.unlink(missing_ok=True)
        run.fail(exc)
        logger.debug('[修改中止] 已清理候选路网，操作 {}，异常类型 {}。', parameters.operation, type(exc).__name__)
        raise
