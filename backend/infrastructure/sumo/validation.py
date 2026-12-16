"""Offline structural gates and bounded SUMO load/strict route diagnostics.

These checks establish executable network quality, not real-world fidelity.
"""
from __future__ import annotations

import asyncio
import math
import random
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process

PROBE_SEED = 42
MAX_PROBES = 24
COUNT_SEMANTICS = (
    'submitted counts supplied OD pairs; routed counts returned routes; unresolved includes '
    'unattempted or failed pairs after a strict batch abort. tested and failed are null when '
    'the batch did not complete; unresolved pairs are not proven unroutable.'
)


class NetworkValidationError(RuntimeError):
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def _permits(lane, kind):
    allow = set(lane.get('allow', '').split())
    disallow = set(lane.get('disallow', '').split())
    return (not allow or 'all' in allow or kind in allow) and not ({'all', kind} & disallow)


def inspect_network(path: Path, vehicle_classes: list[str]) -> tuple[dict, dict, ET.Element]:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError('NET XML missing or empty')
    data = path.read_bytes()
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('NET XML cannot contain DTD or entities')
    root = ET.fromstring(data)
    if root.tag != 'net':
        raise ValueError('NET XML root must be net')
    nodes = [n.get('id') for n in root.findall('junction') if n.get('type') != 'internal'
             and not n.get('id', '').startswith(':')]
    edges = [e for e in root.findall('edge') if e.get('function') != 'internal'
             and not e.get('id', '').startswith(':')]
    ids = [e.get('id') for e in edges]
    if not nodes or None in nodes or len(set(nodes)) != len(nodes) or not edges or None in ids or len(set(ids)) != len(ids):
        raise ValueError('Network requires unique non-internal junctions and edges')
    by_class = {kind: {} for kind in vehicle_classes}
    node_ids = set(nodes)
    for edge in edges:
        if edge.get('from') not in node_ids or edge.get('to') not in node_ids or not edge.findall('lane'):
            raise ValueError('Non-internal edge has invalid junction references or no lanes')
        for lane in edge.findall('lane'):
            for key in ('speed', 'length'):
                value = float(lane.get(key, '0'))
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f'Lane {key} must be finite and positive')
        for kind in vehicle_classes:
            if any(_permits(lane, kind) for lane in edge.findall('lane')):
                by_class[kind][edge.get('id')] = edge
    if any(not values for values in by_class.values()):
        raise ValueError('Network has no usable edges for one or more requested vehicle classes')
    statistics = {'nodes': len(nodes), 'edges': len(set().union(*(set(v) for v in by_class.values()))),
                  'tls_count': len({n.get('id') for n in root.findall('tlLogic')})}
    return statistics, by_class, root


def _component_sizes(graph):
    """Iterative DFS avoids recursion failures on large imported networks."""
    remaining, sizes = set(graph), []
    while remaining:
        pending, count = [next(iter(remaining))], 0
        while pending:
            node = pending.pop()
            if node not in remaining:
                continue
            remaining.remove(node)
            count += 1
            pending.extend(graph[node] & remaining)
        sizes.append(count)
    return sorted(sizes, reverse=True)


def _strong_sizes(graph):
    seen, order = set(), []
    for start in graph:
        if start in seen:
            continue
        pending = [(start, False)]
        while pending:
            node, done = pending.pop()
            if done:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                pending.append((node, True))
                pending.extend((n, False) for n in graph[node] if n not in seen)
    reverse = {n: set() for n in graph}
    for node, targets in graph.items():
        for target in targets:
            reverse[target].add(node)
    seen, sizes = set(), []
    for start in reversed(order):
        if start in seen:
            continue
        pending, count = [start], 0
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            count += 1
            pending.extend(reverse[node] - seen)
        sizes.append(count)
    return sorted(sizes, reverse=True)


async def _tool(command, directory, name):
    log = directory / f'{name}.log'
    try:
        async with asyncio.timeout(30):
            output = await run_process(command, log)
        return {'status': 'pass', 'command': command, 'log': output}
    except (RuntimeError, TimeoutError) as exc:
        return {'status': 'fail', 'command': command, 'log': log.read_text(encoding='utf-8') if log.is_file() else '',
                'error': str(exc) or 'Tool exceeded 30 second validation deadline'}


async def validate_network(path: Path, vehicle_classes: list[str], sumo_home: str = '',
                           sumo_binary: str = 'sumo', duarouter_binary: str = 'duarouter') -> dict:
    report = {'status': 'fail', 'scope': 'structural and executable network checks; no real-world fidelity claim'}
    try:
        statistics, by_class, root = inspect_network(path, vehicle_classes)
    except (ValueError, OSError, ET.ParseError) as exc:
        report['structure'] = {'status': 'fail', 'error': str(exc)}
        raise NetworkValidationError(f'Network structure validation failed: {exc}', report) from exc
    report.update(statistics=statistics, structure={'status': 'pass'},
                  permissions={'status': 'pass', 'usable_edges': {k: len(v) for k, v in by_class.items()}})
    connectivity = {}
    for kind, edges in by_class.items():
        graph = {n: set() for n in edges}
        weak = {n: set() for n in edges}
        # Only explicit SUMO turn connections establish directed route connectivity.
        for connection in root.findall('connection'):
            a, b = connection.get('from'), connection.get('to')
            if a in graph and b in graph:
                source = edges[a].findall('lane')
                target = edges[b].findall('lane')
                try:
                    permits = _permits(source[int(connection.get('fromLane'))], kind) and _permits(target[int(connection.get('toLane'))], kind)
                except (ValueError, TypeError, IndexError):
                    permits = False
                if permits:
                    graph[a].add(b)
                    weak[a].add(b)
                    weak[b].add(a)
        weak_sizes, strong_sizes = _component_sizes(weak), _strong_sizes(graph)
        connectivity[kind] = {'weak_components': len(weak_sizes), 'strong_components': len(strong_sizes),
            'largest_weak_fraction': weak_sizes[0] / len(edges), 'largest_strong_fraction': strong_sizes[0] / len(edges)}
    report['connectivity'] = {'status': 'pass' if all(v['strong_components'] == 1 for v in connectivity.values()) else 'review_required',
                              'classes': connectivity}
    try:
        sumo = find_binary(sumo_binary, sumo_home)
        router = find_binary(duarouter_binary, sumo_home)
    except RuntimeError as exc:
        report['sumo_load'] = {'status': 'fail', 'error': str(exc), 'log': ''}
        raise NetworkValidationError(str(exc), report) from exc
    with tempfile.TemporaryDirectory(prefix='sumo-validation-') as temporary:
        directory = Path(temporary)
        report['sumo_load'] = await _tool([str(sumo), '--net-file', str(path), '--begin', '0', '--end', '0',
            '--no-step-log', 'true', '--xml-validation', 'never'], directory, 'sumo-load')
        if report['sumo_load']['status'] != 'pass':
            logger.debug('[路网加载] SUMO 未能加载候选路网，原因 {}', report['sumo_load'].get('error'))
            raise NetworkValidationError('SUMO could not load generated network', report)
        trips = ET.Element('routes')
        randomizer = random.Random(PROBE_SEED)
        for index, kind in enumerate(vehicle_classes):
            ET.SubElement(trips, 'vType', id=f'probe_type_{index}', vClass=kind)
            edge_ids = sorted(by_class[kind])
            pairs = set()
            budget = min(MAX_PROBES // len(vehicle_classes), len(edge_ids) * (len(edge_ids) - 1))
            while len(pairs) < budget:
                a, b = randomizer.sample(edge_ids, 2)
                pairs.add((a, b))
            for a, b in sorted(pairs):
                ET.SubElement(trips, 'trip', id=f'probe_{len(trips)}', type=f'probe_type_{index}', depart='0', **{'from': a, 'to': b})
        tested = len(trips.findall('trip'))
        if tested:
            source, target = directory / 'probe.trips.xml', directory / 'probe.rou.xml'
            ET.ElementTree(trips).write(source, encoding='utf-8', xml_declaration=True)
            diagnostic = await _tool([str(router), '--net-file', str(path), '--route-files', str(source),
                '--output-file', str(target), '--seed', str(PROBE_SEED), '--ignore-errors', 'false',
                '--repair', 'false', '--no-step-log', 'true', '--xml-validation', 'never'], directory, 'duarouter')
            try:
                routed = len(ET.parse(target).getroot().findall('vehicle')) if target.is_file() else 0
            except ET.ParseError:
                routed = 0
            completed = diagnostic['status'] == 'pass'
            unresolved = tested - routed
            diagnostic.update(status='pass' if completed and unresolved == 0 else 'review_required',
                              submitted=tested, tested=tested if completed else None, routed=routed,
                              failed=0 if completed and unresolved == 0 else None, unresolved=unresolved,
                              batch_completed=completed, count_semantics=COUNT_SEMANTICS,
                              seed=PROBE_SEED, strict=True)
        else:
            diagnostic = {'status': 'review_required', 'submitted': 0, 'tested': 0, 'routed': 0, 'failed': 0,
                          'unresolved': 0, 'batch_completed': False, 'count_semantics': COUNT_SEMANTICS,
                          'seed': PROBE_SEED, 'strict': True, 'log': '', 'reason': 'Fewer than two usable edges'}
        report['routeability'] = diagnostic
    report['status'] = ('pass' if all(report[key]['status'] == 'pass' for key in
                        ('connectivity', 'routeability')) else 'review_required')
    logger.info('[路网校验] 结构、通行权限及 SUMO 加载通过，节点 {} 个，可用道路 {} 条。',
                statistics['nodes'], statistics['edges'])
    if report['connectivity']['status'] != 'pass':
        logger.warning('[连通性] 各车型强连通分量数量为 {}，部分道路间的可达性需要复核。',
                       '、'.join(f"{k} {v['strong_components']}" for k, v in connectivity.items()))
    if diagnostic['status'] == 'pass':
        logger.info('[路径探测] duarouter 已完成全部 {} 组路径探测，返回 {} 条有效路线。',
                    diagnostic['submitted'], diagnostic['routed'])
    else:
        detail = diagnostic.get('error') or diagnostic.get('reason') or diagnostic.get('log') or '未返回全部路径'
        reason = detail.splitlines()[0]
        disconnected = re.search(r"No connection between edge '([^']+)' and edge '([^']+)'", reason)
        if disconnected:
            reason = f'duarouter 未找到 {disconnected[1]} 到 {disconnected[2]} 的路径。'
        logger.warning('[路径探测] 提交 {} 组，返回 {} 组，{} 组未确认，{}。{}',
                       diagnostic['submitted'], diagnostic['routed'], diagnostic['unresolved'],
                       '批次已结束' if diagnostic['batch_completed'] else '批次未完成', reason)
        logger.debug('[路径诊断] {}', detail)
    return report
