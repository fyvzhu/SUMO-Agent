"""Apply scoped PlainXML edits, rebuild through SUMO, then publish atomically."""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.logging import logger
from backend.skill_runtime.edit_models import EditParameters, VEHICLE_CLASSES
from backend.skill_runtime.operation_labels import EDIT_LABELS
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.output import OutputRun
from .environment import find_binary
from .process_runner import run_process
from .network_topology import permits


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


def _permission_change(lane, parameters):
    """A restriction is incremental unless a full replacement was requested."""
    if parameters.allow is not None:
        return 'allow', parameters.allow
    requested = set(parameters.disallow)
    if parameters.permission_mode == 'replace':
        return 'disallow', sorted(requested)
    restricted = parameters.permission_mode != 'remove'
    white = lane.get('allow', '').split()
    if white and 'all' not in white:
        permitted = set(white) - requested if restricted else set(white) | requested
        return ('allow', sorted(permitted)) if permitted else ('disallow', ['all'])
    banned = set(lane.get('disallow', '').split())
    if 'all' in banned and not restricted:
        return 'allow', sorted(requested)
    return 'disallow', sorted(banned | requested if restricted else banned - requested)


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
                attr, classes = _permission_change(lane, parameters)
                lane.attrib.pop('allow',None)
                lane.attrib.pop('disallow',None)
                if classes:
                    lane.set(attr, ' '.join(classes))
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


def _priority_hints(root, edges, selected):
    original = _edges(root)
    existing = {_connection_key(x): x for x in root.findall('connection')}
    # Lane count breaks ties in SUMO's default right-of-way heuristic. Preserve
    # existing major approaches during reconstruction, then restore edge metadata.
    nodes = {original[k].get(end) for k in selected for end in ('from','to')}
    for j in root.findall('junction'):
        if j.get('id') not in nodes or j.get('type') not in ('priority','traffic_light'):
            continue
        incoming = {k for k,e in original.items() if e.get('to') == j.get('id')}
        main = {key[0] for key,x in existing.items() if key[0] in incoming and x.get('state') in ('M','O')}
        if len(main)==2 and len(incoming)>2:
            high = max(int(edges[k].get('priority','0')) for k in incoming)+1
            for k in main:
                edges[k].set('priority',str(high))


def _movement_pairs(connections):
    pairs = defaultdict(list)
    for link in connections.iterfind('connection'):
        if link.get('to') and not link.get('from').startswith(':') and not link.get('to').startswith(':'):
            pairs[link.get('from'), link.get('to')].append(link)
    return pairs


def _topology_connections(connections, surviving, added, removed):
    """Recompute only approaches that gain or lose an exit. Keep protected turn rules."""
    pairs = _movement_pairs(connections)
    approaches = {a for a,b in pairs if b in removed and a in surviving}
    extra = set()
    for k in added:
        start = surviving[k].get('from')
        for a, edge in surviving.items():
            if edge.get('to') == start and edge.get('from') != surviving[k].get('to'):
                approaches.add(a)
                extra.add((a,k))
    # Keep lane-specific restrictions explicit. Do not loosen a protected turn.
    protected = {a for (a,b),links in pairs.items() if b in surviving and
                 any(c.get('allow') or c.get('disallow') for c in links)}
    if any(a in protected for a,b in extra):
        raise ValueError('新增道路涉及受限车道连接，无法安全自动分配。')
    approaches -= protected
    retained = {(a,b) for a,b in pairs if a in approaches and b in surviving}
    connections[:] = [c for c in connections if c.tag not in ('connection','delete') or
                      (c.get('from') in surviving and (not c.get('to') or c.get('to') in surviving) and
                       (c.tag == 'delete' or c.get('from') not in approaches))]
    for a in sorted(approaches - {a for a,b in retained | extra}):
        ET.SubElement(connections,'connection',{'from':a})
    for a,b in sorted(retained | extra):
        ET.SubElement(connections,'connection',{'from':a,'to':b})
    logger.info('[车道分配] 道路增删影响 {} 条进口道，按剩余出口及新增道路局部重算。',len(approaches))


def _native_inputs(roots, selected):
    """Give netconvert road destinations, never a lane template. Keep the original XML for publication."""
    links = roots['con']
    pairs = _movement_pairs(links)
    approaches = selected | {a for a,b in pairs if b in selected}
    draft = ET.Element('connections')
    draft.extend(c for c in links if c.tag != 'connection' or c.get('from') not in approaches)
    for a,b in sorted(pairs):
        if a in approaches:
            ET.SubElement(draft, 'connection', {'from':a, 'to':b})
    # The draft is used only to read lane indices. No generated signal program is published.
    return {'con':draft, 'tll':ET.Element('tlLogics')}


def _remap_connections(roots, source, inferred, selected, turn):
    """Splice only affected pairs back into the original PlainXML and its signal bindings."""
    old, proposed = _movement_pairs(source), _movement_pairs(inferred)
    edges = _edges(source)
    moves = {pair for pair in old if selected.intersection(pair)}
    replacements = {}
    for pair in sorted(moves):
        a,b = pair
        links = proposed.get(pair, [])
        if not links:
            raise ValueError(f'SUMO 未能保留原来的通行方向 {a} → {b}，未发布修改。')
        replacements[pair] = {_connection_key(c) for c in links}

    # Some channelised approaches have fewer receiving lanes than entering lanes.
    # Retain a still-valid original link if SUMO leaves that existing lane stranded.
    target_edges = _edges(inferred)
    used = {(a,i) for keys in replacements.values() for a,b,i,j in keys}
    for pair in sorted(moves):
        a,b = pair
        for c in old[pair]:
            key = _connection_key(c)
            if ((a,key[2]) not in used and a in selected
                    and int(key[2]) < len(target_edges[a].findall('lane'))
                    and int(key[3]) < len(target_edges[b].findall('lane'))):
                replacements[pair].add(key)
                logger.info('[车道分配] SUMO 未分配车道 {}_{}，保留原有合法出口 {}。',a,key[2],b)

    # With one legal destination SUMO sometimes leaves the extra lane open-ended
    # (e.g. three left-turn lanes feeding two). Constrain the merge to that exit.
    if not turn:
        for a in selected:
            choices = [p for p in moves if p[0]==a]
            if len(choices) != 1:
                continue
            pair, = choices
            b = pair[1]
            j = max(int(key[3]) for key in replacements[pair])
            for i in range(len(edges[a].findall('lane')),len(target_edges[a].findall('lane'))):
                if (a,str(i)) not in used:
                    replacements[pair].add((a,b,str(i),str(j)))
                    logger.info('[车道分配] 道路 {} 只有一个合法出口，新增车道 {} 汇入 {}_{}。',a,i,b,j)
    if turn:
        allowed = {'left':'lL','right':'rR','straight':'s'}[turn]
        for a in selected:
            start, end = len(edges[a].findall('lane')), len(target_edges[a].findall('lane'))
            choices = [c for pair in sorted(moves) if pair[0]==a for c in old[pair] if c.get('dir') in allowed]
            if not choices or start >= end:
                raise ValueError('指定新增车道用途时，需要增加车道并选择原有通行方向。')
            # An explicit request constrains only the additional lanes.
            for pair in moves:
                if pair[0] == a:
                    replacements[pair] = {k for k in replacements[pair] if int(k[2]) < start}
                    if not replacements[pair] and old[pair][0].get('dir') not in allowed:
                        replacements[pair].update(_connection_key(c) for c in old[pair])
            choice = choices[0] if turn == 'right' else choices[-1]
            for lane in range(start,end):
                b = choice.get('to')
                replacements[a,b].add((a,b,str(lane),choice.get('toLane')))

    # Preserve a link's restrictions and signal group when its lane number changes.
    for tag in ('con', 'tll'):
        xml = roots[tag]
        groups = _movement_pairs(xml)
        xml[:] = [c for c in xml if c.tag != 'connection' or (c.get('from'),c.get('to')) not in moves]
        for pair in sorted(moves & groups.keys()):
            templates = groups[pair]
            for key in sorted(replacements[pair]):
                def distance(c):
                    src = abs(int(c.get('fromLane'))-int(key[2]))
                    dst = abs(int(c.get('toLane'))-int(key[3]))
                    return (dst,src) if pair[0] in selected else (src,dst)
                template = min(templates, key=distance)
                ET.SubElement(xml,'connection',dict(template.attrib, fromLane=key[2], toLane=key[3]))
    logger.info('[车道分配] SUMO 已重算 {} 组上下游连接，保留原有道路去向和信号控制。',len(moves))


def _local_lane_result(source, rebuilt, selected):
    """Keep each affected SUMO junction together with all its internal lanes and conflicts.

    A PlainXML round trip can reinterpret distant junctions in older SUMO versions.
    Leave those junctions and the source signal programs entirely untouched.
    """
    original = _edges(source)
    nodes = {original[k].get(end) for k in selected for end in ('from','to')}
    incident = {k for k,e in original.items() if e.get('from') in nodes or e.get('to') in nodes}
    incoming = {k for k in incident if original[k].get('to') in nodes}

    def local(item):
        key = item.get('id')
        if item.tag == 'junction':
            return key in nodes or (key.startswith(':') and key[1:].rsplit('_',2)[0] in nodes)
        if item.tag == 'connection':
            key = item.get('from')
            return key in incoming or (key.startswith(':') and key[1:].rsplit('_',1)[0] in nodes)
        if item.tag == 'edge':
            return key in incident or (key.startswith(':') and key[1:].rsplit('_',1)[0] in nodes)
        return False

    # Keep the source version's permissions (old SUMO files may omit newer
    # classes such as subway), names and custom metadata. Use native geometry.
    for k, edge in _edges(rebuilt).items():
        if k not in incident:
            continue
        prior = original[k]
        for attribute in ('name','priority','type'):
            if attribute in prior.attrib:
                edge.set(attribute,prior.get(attribute))
            else:
                edge.attrib.pop(attribute,None)
        lanes = prior.findall('lane')
        for i,lane in enumerate(edge.findall('lane')):
            template = lanes[min(i,len(lanes)-1)]
            for attr in ('allow','disallow'):
                lane.attrib.pop(attr,None)
                if attr in template.attrib:
                    lane.set(attr,template.get(attr))

    # Different netconvert versions can reclassify signal-off priorities and
    # shallow forks. Keep original annotations for the very same movement.
    old = _movement_pairs(source)
    for link in rebuilt.iterfind('connection'):
        if link.get('from') not in incoming:
            continue
        pair = link.get('from'),link.get('to')
        previous = old.get(pair,())
        for c in previous:
            if (_connection_key(c) == _connection_key(link) and c.get('tl')
                    and c.get('tl') == link.get('tl') and c.get('linkIndex') == link.get('linkIndex')
                    and c.get('state') in ('o','O') and link.get('state') in ('o','O')):
                link.set('state',c.get('state'))
        if previous and link.get('dir') in ('L','R') and all(c.get('dir')=='s' for c in previous):
            link.set('dir','s')

    result = ET.Element('net',source.attrib)
    inserted = set()
    for item in source:
        if item.tag in ('edge','junction','connection') and item.tag not in inserted:
            result.extend(x for x in rebuilt.iterfind(item.tag) if local(x))
            inserted.add(item.tag)
        if not local(item):
            result.append(item)
    return result


def _check_lanes(before, after, selected, count):
    a,b = _edges(before),_edges(after)
    if a.keys()!=b.keys() or any(len(e.findall('lane'))!=(count if k in selected else len(a[k].findall('lane'))) for k,e in b.items()):
        raise ValueError('车道数量变化超出指定范围，未发布修改。')
    for eid in selected:
        for src, dst in zip(a[eid].findall('lane'), b[eid].findall('lane')):
            if any(permits(src,kind)!=permits(dst,kind) for kind in VEHICLE_CLASSES):
                raise ValueError(f'道路 {eid} 原有车道的通行权限发生变化，未发布修改。')
    old,new = _movement_pairs(before),_movement_pairs(after)
    if old.keys() != new.keys():
        start,end = min(old.keys() ^ new.keys())
        raise ValueError(f'检测到未授权的通行方向变化 {start} → {end}，未发布修改。')
    def programs(net):
        return {(t.get('id'),t.get('programID')): (t.get('type'),t.get('offset'),
                [p.attrib for p in t.findall('phase')]) for t in net.findall('tlLogic')}
    if programs(before) != programs(after):
        raise ValueError('修改车道数导致原信号方案变化，未发布修改。')
    signals = defaultdict(list)
    for program in before.iterfind('tlLogic'):
        signals[program.get('id')].extend(phase.get('state') for phase in program.iterfind('phase'))

    def signal_states(links):
        return {(c.get('tl'),tuple(state[int(c.get('linkIndex'))] for state in signals[c.get('tl')]))
                for c in links if c.get('tl')}

    def fixed(links):
        return {(_connection_key(c),c.get('dir'),c.get('state'),c.get('tl'),c.get('linkIndex'),c.get('linkIndex2'))
                for c in links}
    def movements(links):
        return {(c.get('dir'),c.get('tl'),c.get('allow'),c.get('disallow')) for c in links}
    def allowed_turns(links, edges):
        source = edges[links[0].get('from')].findall('lane')
        target = edges[links[0].get('to')].findall('lane')
        result = set()
        for c in links:
            path = (source[int(c.get('fromLane'))], c, target[int(c.get('toLane'))])
            allowed = {kind for kind in VEHICLE_CLASSES if all(permits(x,kind) for x in path)}
            if not allowed:
                raise ValueError('车道连接没有共同允许的车型，未发布修改。')
            result.update(allowed)
        return result

    exits = defaultdict(set)
    prior_exits = defaultdict(set)
    for pair,links in old.items():
        if not selected.intersection(pair):
            if fixed(links) != fixed(new[pair]):
                raise ValueError(f'关联道路 {pair[0]} → {pair[1]} 的连接或优先关系发生变化，未发布修改。')
        elif movements(links) != movements(new[pair]) or allowed_turns(links,a) != allowed_turns(new[pair],b):
            raise ValueError(f'道路 {pair[0]} → {pair[1]} 的转向、信号或通行权限发生变化，未发布修改。')
        if selected.intersection(pair):
            bindings = {(c.get('tl'),c.get('linkIndex'),c.get('linkIndex2')) for c in links}
            if (any((c.get('tl'),c.get('linkIndex'),c.get('linkIndex2')) not in bindings for c in new[pair])
                    or signal_states(links) != signal_states(new[pair])):
                raise ValueError(f'道路 {pair[0]} → {pair[1]} 的信号分组发生变化，未发布修改。')
        if pair[0] in selected:
            prior_exits[pair[0]].update(int(c.get('fromLane')) for c in links)
            exits[pair[0]].update(int(c.get('fromLane')) for c in new[pair])
    for eid, connected in exits.items():
        for lane in b[eid].findall('lane'):
            idx = int(lane.get('index'))
            if idx not in connected and permits(lane,'passenger'):
                if idx >= len(a[eid].findall('lane')) or idx in prior_exits[eid]:
                    raise ValueError(f'道路 {eid} 的车道 {idx} 缺少出向连接，未发布修改。')
    logger.info('[连接核对] 已核对 {} 条目标道路和 {} 组通行方向，未改变无关道路连接。',len(selected),len(old))


def _check_edit_scope(parameters, plan, diff, final, source):
    """Check the requested result independently of sampled route quality."""
    if (set(diff['added_edges']) != set(plan.get('added_edge_ids', ()))
            or set(diff['deleted_edges']) != set(plan.get('removed_edge_ids', ()))):
        raise ValueError('实际增删的道路与确认的修改范围不一致，未发布修改。')
    if parameters.operation in ('delete_edges','set_oneway','crop','add_edge'):
        added, removed = set(diff['added_edges']), set(diff['deleted_edges'])
        original, current = set(_movement_pairs(source)), set(_movement_pairs(final))
        if any(not added.intersection(pair) for pair in current-original):
            raise ValueError('路网重建增加未授权的道路去向，未发布修改。')
        if any(not removed.intersection(pair) for pair in original-current):
            raise ValueError('路网重建丢失未删除道路间的通行方向，未发布修改。')
    if parameters.operation in ('set_speed', 'set_permissions'):
        if diff['changed_edges'].keys() - set(plan['edge_ids']):
            raise ValueError('检测到目标以外的道路属性变化，未发布修改。')
        original = {l.get('id'): l for e in _edges(source).values() for l in e.findall('lane')}
        if set(original) != {l.get('id') for e in _edges(final).values() for l in e.findall('lane')}:
            raise ValueError('属性修改不能增删车道')
        for eid, edge in _edges(final).items():
            for lane in edge.findall('lane'):
                before = original[lane.get('id')]
                if eid not in parameters.edge_ids and lane.get('id') not in parameters.lane_ids:
                    if before.attrib != lane.attrib:
                        raise ValueError('非目标车道被修改，拒绝发布')
                    continue
                allowed = {'speed'} if parameters.operation == 'set_speed' else {'allow', 'disallow'}
                if any(before.get(k) != lane.get(k) for k in (before.attrib.keys() | lane.attrib.keys()) - allowed):
                    raise ValueError('目标车道的无关属性发生变化')
                if parameters.operation == 'set_speed':
                    if abs(float(lane.get('speed')) - parameters.speed_kmh / 3.6) > 0.005:
                        raise ValueError('目标车道限速与指定值不一致。')
                else:
                    attr, classes = _permission_change(before, parameters)
                    if (set(lane.get(attr, '').split()) != set(classes)
                            or lane.get('allow' if attr == 'disallow' else 'disallow')):
                        raise ValueError('目标车道通行权限与指定值不一致。')
    elif parameters.operation == 'set_connections':
        links = {_connection_key(c) for c in final.iterfind('connection')}
        for change in parameters.connections:
            key = (change.from_edge, change.to_edge, str(change.from_lane), str(change.to_lane))
            if (key in links) != (change.action == 'add'):
                raise ValueError('重建后的车道连接与指定操作不一致，未发布修改。')
    elif parameters.operation == 'add_edge':
        new = parameters.new_edge
        edges = _edges(final)
        for eid in plan['added_edge_ids']:
            edge = edges[eid]
            ends = (new.from_junction, new.to_junction)
            if (edge.get('from'), edge.get('to')) != (ends if eid == new.id else ends[::-1]) or len(edge.findall('lane')) != new.num_lanes:
                raise ValueError('新增道路的方向或车道数与指定值不一致，未发布修改。')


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
    if removed or operation == 'add_edge':
        _topology_connections(connections, surviving, resolved.get('added_edge_ids',()), removed)
    affected_tls = {c.get('tl') for c in source_root.findall('connection')
                    if c.get('tl') and c.get('from') in original and original[c.get('from')].get('to') in affected_nodes}
    if operation == 'set_lane_count':
        affected_tls.clear()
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
    phase = '读取源路网'
    async def execute(command, directory, name):
        log_file = directory / (name + '.log')
        started = time.monotonic()
        item = {'stage': name, 'command': command}
        run.content['process_logs'].append(item)
        try:
            output = await run_process(command, log_file)
            operation = {'export':'导出可编辑的道路和车道连接','infer':'推断目标道路及上下游车道连接',
                         'rebuild':'重建路口、车道连接及信号依赖'}[name]
            logger.info('[{}] netconvert 已{}，耗时 {:.2f} 秒。',
                        '修改准备' if name == 'export' else '路网重建', operation, time.monotonic()-started)
            return output
        finally:
            if log_file.exists():
                item['log'] = log_file.read_text(encoding='utf-8', errors='replace')
            run.save()
    try:
        logger.info('[路网读取] 已核对源文件版本和修改目标，准备执行{}。', EDIT_LABELS[parameters.operation])
        await run.notify('正在导出源路网并解析精确编辑目标', progress)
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
                if file_sha256(source) != source_hash:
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
                await run.notify('正在重建路口、车道连接和信号灯依赖', progress)
                command = [str(binary), '--node-files', str(paths['nod']), '--edge-files', str(paths['edg']),
                    '--connection-files', str(paths['con']), '--tllogic-files', str(paths['tll']),
                    '--output.street-names', 'true', '--offset.disable-normalization', 'true', '--output-file', str(candidate)]
                command.append('--no-turnarounds')
                if parameters.operation == 'set_lane_count':
                    phase = '车道功能分配'
                    original = _edges(root)
                    selected = {k for k in parameters.edge_ids if len(original[k].findall('lane')) != parameters.num_lanes}
                    if selected:
                        draft = _native_inputs(roots, selected)
                        for kind, element in draft.items():
                            ET.ElementTree(element).write(paths[kind],encoding='utf-8',xml_declaration=True)
                        await execute([arg for arg in command if arg != '--no-turnarounds'], directory, 'infer')
                        _remap_connections(roots, root, _read(candidate)[1], selected, parameters.new_lane_turn)
                        for kind in draft:
                            ET.ElementTree(roots[kind]).write(paths[kind],encoding='utf-8',xml_declaration=True)
                    plain_edges = _edges(roots['edg'])
                    _priority_hints(root, plain_edges, selected)
                    ET.ElementTree(roots['edg']).write(paths['edg'],encoding='utf-8',xml_declaration=True)
                phase = '路网重建'
                await execute(command, directory, 'rebuild')
                _, candidate_root = _read(candidate)
                if parameters.operation == 'set_lane_count':
                    candidate_root = _local_lane_result(root, candidate_root, selected)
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
            await run.notify('正在执行 SUMO 加载和路径诊断', progress)
            from .network_processing import condition_network
            phase = '路网校验'
            processing = await condition_network(candidate, parameters.vehicle_classes,
                getattr(runtime,'sumo_home',''), netconvert_binary=getattr(runtime,'netconvert_binary','netconvert'),
                progress=progress, extract_core=False, edit=(root, run.content['resolved_edits']))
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
            _check_edit_scope(parameters, run.content['resolved_edits'], diff, final_root, root)
            logger.info('[差异分析] 道路属性或几何变化 {} 条，新增 {} 条，删除 {} 条，连接新增 {} 条、删除 {} 条。',
                        len(diff['changed_edges']), len(diff['added_edges']), len(diff['deleted_edges']),
                        len(diff['added_connections']), len(diff['deleted_connections']))
            report = processing['validation']
            run.content['processing'] = processing
            if file_sha256(source) != source_hash:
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
                'artifacts': {'network':target.name}, 'output_sha256': file_sha256(candidate),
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
