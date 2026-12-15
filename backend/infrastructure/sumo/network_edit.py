"""Apply scoped PlainXML edits, rebuild through SUMO, then publish atomically."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import os
import shutil
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.infrastructure.logging import logger
from backend.skill_runtime.edit_models import EditParameters
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.output import OutputRun
from .environment import find_binary
from .process_runner import run_process
from .validation import validate_network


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


def _lane(edge, index):
    lane = edge.find(f"lane[@index='{index}']")
    if lane is None:
        lane = ET.SubElement(edge, 'lane', index=str(index))
    return lane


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


def _apply(parameters, source_root, plain_edges, plain_nodes, connections, tls):
    original, lanes, nodes = _resolve(parameters, source_root)
    edges = {e.get('id'): e for e in plain_edges.findall('edge')}
    selected = set(parameters.edge_ids)
    selected.update(lanes[id_][0] for id_ in parameters.lane_ids)
    affected_nodes, removed = set(), set()
    operation = parameters.operation
    resolved = {'operation': operation, 'edge_ids': sorted(selected), 'lane_ids': list(parameters.lane_ids),
                'connections': [c.model_dump() for c in parameters.connections]}
    if operation in {'set_speed', 'set_permissions'}:
        for id_ in selected:
            edge = edges[id_]
            if operation == 'set_permissions':
                edge.attrib.pop('allow', None)
                edge.attrib.pop('disallow', None)
                for original_lane in original[id_].findall('lane'):
                    lane = _lane(edge, int(original_lane.get('index')))
                    for key in ('allow', 'disallow'):
                        lane.attrib.pop(key, None)
                        if original_lane.get(key):
                            lane.set(key, original_lane.get(key))
            indices = (range(len(original[id_].findall('lane'))) if id_ in parameters.edge_ids else
                       [lanes[lane_id][1] for lane_id in parameters.lane_ids if lanes[lane_id][0] == id_])
            for index in indices:
                lane = _lane(edge, index)
                if operation == 'set_speed':
                    lane.set('speed', str(parameters.speed_kmh / 3.6))
                else:
                    key = 'allow' if parameters.allow is not None else 'disallow'
                    other = 'disallow' if key == 'allow' else 'allow'
                    # Permissions inherited from edge must also be replaced for just this lane.
                    lane.attrib.pop(other, None)
                    lane.set(key, ' '.join(getattr(parameters, key)))
    elif operation == 'set_lane_count':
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
    rebuild_turns = operation in {'delete_edges','set_oneway','crop','set_lane_count','add_edge'}
    for connection in list(connections):
        if connection.tag not in {'connection','delete'}:
            continue
        start, end = connection.get('from'), connection.get('to')
        if start not in surviving or end not in surviving or (rebuild_turns and surviving[start].get('to') in affected_nodes):
            connections.remove(connection)
    affected_tls = {c.get('tl') for c in source_root.findall('connection')
                    if c.get('tl') and c.get('from') in original and original[c.get('from')].get('to') in affected_nodes}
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
    async def execute(command, directory, name):
        log_file = directory / (name + '.log')
        item = {'stage': name, 'command': command}
        run.content['process_logs'].append(item)
        try:
            return await run_process(command, log_file)
        finally:
            if log_file.exists():
                item['log'] = log_file.read_text(encoding='utf-8', errors='replace')
            run.save()
    try:
        logger.info('Network edit started operation={} edges={}', parameters.operation, len(parameters.edge_ids))
        await notify('正在导出源路网并解析精确编辑目标')
        # SUMO's Windows PlainXML config exporter cannot write some Unicode paths.
        # Use its system temporary directory and stage publication separately.
        with tempfile.TemporaryDirectory(prefix='sumo-edit-') as temporary:
            directory = Path(temporary)
            snapshot = directory / 'source.net.xml'
            # Hash the exact immutable bytes passed to SUMO immediately before execution.
            if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                raise ValueError('Source SHA256 changed before execution')
            if parameters.name_overlay:
                ET.ElementTree(root).write(snapshot,encoding='utf-8',xml_declaration=True)
            else:
                snapshot.write_bytes(data)
            prefix = directory / 'plain'
            await execute([str(binary), '--sumo-net-file', str(snapshot), '--plain-output-prefix', str(prefix),
                '--output.street-names', 'true', '--output-file', str(directory/'export.net.xml')], directory, 'export')
            paths = {kind: directory / f'plain.{kind}.xml' for kind in ('edg','nod','con','tll')}
            roots = {kind: _read(path)[1] for kind, path in paths.items()}
            resolved = _apply(parameters, root, roots['edg'], roots['nod'], roots['con'], roots['tll'])
            run.content['resolved_edits'] = resolved
            for kind, element in roots.items():
                ET.ElementTree(element).write(paths[kind], encoding='utf-8', xml_declaration=True)
            candidate = directory/'candidate.net.xml'
            await notify('正在重建路口、车道连接和信号灯依赖')
            command = [str(binary), '--node-files', str(paths['nod']), '--edge-files', str(paths['edg']),
                '--connection-files', str(paths['con']), '--tllogic-files', str(paths['tll']),
                '--output.street-names', 'true', '--offset.disable-normalization', 'true', '--output-file', str(candidate)]
            await execute(command, directory, 'rebuild')
            _, candidate_root = _read(candidate)
            # PlainXML keeps the existing XY geometry; retain its geographic frame.
            source_location=root.find('location')
            if source_location is not None:
                target_location=candidate_root.find('location')
                if target_location is None:target_location=ET.SubElement(candidate_root,'location')
                boundary=target_location.get('convBoundary')
                target_location.attrib.update(source_location.attrib)
                if boundary:target_location.set('convBoundary',boundary)
                ET.ElementTree(candidate_root).write(candidate,encoding='utf-8',xml_declaration=True)
            run.content['edit_diff'] = _diff(_snapshot(root), _snapshot(candidate_root))
            await notify('正在执行 SUMO 加载和路径诊断')
            from .network_processing import condition_network
            processing = await condition_network(candidate, parameters.vehicle_classes,
                getattr(runtime,'sumo_home',''), netconvert_binary=getattr(runtime,'netconvert_binary','netconvert'),
                progress=progress, extract_core=False)
            report = processing['validation']
            run.content['processing'] = processing
            if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                raise ValueError('Source changed during editing; candidate was not published')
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
        logger.info('Network edit completed operation={} quality={}', parameters.operation, report['status'])
        return SkillResult({'network':target, 'metadata':run.manifest_path, 'log':run.manifest_path}, metadata)
    except (Exception, asyncio.CancelledError) as exc:
        if staging is not None:
            staging.unlink(missing_ok=True)
        if published:
            target.unlink(missing_ok=True)
        run.fail(exc)
        logger.exception('Network edit failed operation={}', parameters.operation)
        raise
