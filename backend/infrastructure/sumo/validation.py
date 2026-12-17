"""Offline structural gates and bounded SUMO load/strict route diagnostics.

These checks establish executable network quality, not real-world fidelity.
"""
from __future__ import annotations

import asyncio
import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process
from .network_topology import RoadTopology, MAX_PROBES, permits, compare_edit, edit_targets
from .route_probes import diagnose


class NetworkValidationError(RuntimeError):
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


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
            if any(permits(lane, kind) for lane in edge.findall('lane')):
                by_class[kind][edge.get('id')] = edge
    if any(not values for values in by_class.values()):
        raise ValueError('Network has no usable edges for one or more requested vehicle classes')
    statistics = {'nodes': len(nodes), 'edges': len(set().union(*(set(v) for v in by_class.values()))),
                  'tls_count': len({n.get('id') for n in root.findall('tlLogic')})}
    return statistics, by_class, root


async def _tool(command, directory, name, *, timeout=30):
    log = directory / f'{name}.log'
    try:
        async with asyncio.timeout(timeout):
            output = await run_process(command, log)
        return {'status': 'pass', 'command': command, 'log': output}
    except (RuntimeError, OSError) as exc:
        return {'status': 'fail', 'timeout': isinstance(exc, TimeoutError), 'command': command,
                'log': log.read_text(encoding='utf-8', errors='replace')[-16384:] if log.is_file() else '',
                'error': str(exc) or f'Tool exceeded {timeout:g} second validation deadline'}


def _quality(checks):
    statuses = {check['status'] for check in checks}
    if 'review_required' in statuses:
        return 'review_required'
    return 'advisory' if 'advisory' in statuses else 'pass'


async def validate_network(path: Path, vehicle_classes: list[str], sumo_home: str = '',
                           sumo_binary: str = 'sumo', duarouter_binary: str = 'duarouter', *, edit=None) -> dict:
    report = {'status': 'fail', 'scope': 'structural and executable network checks; no real-world fidelity claim'}
    try:
        statistics, by_class, root = inspect_network(path, vehicle_classes)
    except (ValueError, OSError, ET.ParseError) as exc:
        report['structure'] = {'status': 'fail', 'error': str(exc)}
        raise NetworkValidationError(f'Network structure validation failed: {exc}', report) from exc
    report.update(statistics=statistics, structure={'status': 'pass'},
                  permissions={'status': 'pass', 'usable_edges': {k: len(v) for k, v in by_class.items()}})
    if not by_class:
        raise NetworkValidationError('At least one vehicle class is required', report)
    connectivity, probes = {}, {}
    for i, kind in enumerate(by_class):
        topology = RoadTopology(root, kind)
        stats = topology.diagnostics()
        connectivity[kind] = stats
        budget = max(1, MAX_PROBES // len(by_class) + int(i < MAX_PROBES % len(by_class)))
        focus = set()
        if edit is not None:
            source, plan = edit
            before = RoadTopology(source, kind)
            focus = edit_targets(plan, before)
            baseline = before.sample(budget, focus)
            delta = compare_edit(before, topology, plan, baseline)
            stats['comparison'] = delta
            if delta['status'] != 'pass':
                stats['status'] = 'review_required'
            logger.log('INFO' if delta['status'] == 'pass' else 'WARNING',
                       '[修改复核] {} {}可达组合 {} → {}，丢失 {} 组，非预期丢失 {} 组，异常转向丢失 {} 个。',
                       kind, '全量' if delta['exhaustive'] else '抽样', delta['before'], delta['after'],
                       delta['lost'], delta['unexpected_lost'], delta['unexpected_turns'])
            del before
        pairs = topology.sample(budget, focus)
        if not pairs:
            stats['status'] = 'review_required'
        for (a, b), label in pairs.items():
            identifier = f'probe_{len(probes)+1}'
            probes[identifier] = dict(id=identifier, vehicle_class=kind, origin=a, destination=b, category=label)
        logger.info('[道路分类] {} 可用入口 {} 条、出口 {} 条、内部道路 {} 条，异常端点道路 {} 条。',
                    kind, stats['entries'], stats['exits'], stats['interior'], stats['unexpected_count'])
        del topology
    report['connectivity'] = {'status': _quality(connectivity.values()), 'classes': connectivity}
    try:
        sumo = find_binary(sumo_binary, sumo_home)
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
        try:
            router = find_binary(duarouter_binary, sumo_home)
        except RuntimeError as exc:
            diagnostic = await diagnose(None, path, directory, probes, _tool, unavailable=str(exc))
        else:
            diagnostic = await diagnose(router, path, directory, probes, _tool)
        report['routeability'] = diagnostic
    # Only downgrade local gaps after loading and validating at least one
    # route per vehicle class. Never downgrade a regression against the source.
    if diagnostic['status'] in {'pass', 'advisory'}:
        for kind, stats in connectivity.items():
            if (stats['weak_components'] == 1 and stats['entries'] and stats['exits']
                    and 0 < stats['off_corridor'] < len(by_class[kind])
                    and stats.get('comparison', {}).get('status', 'pass') == 'pass'
                    and any(p['vehicle_class'] == kind and p['status'] == 'routed' for p in probes.values())):
                stats['status'] = 'advisory'
        report['connectivity']['status'] = _quality(connectivity.values())
    for kind, stats in connectivity.items():
        logger.log('WARNING' if stats['status'] == 'review_required' else 'INFO',
                   '[连通性] {} 弱连通分量 {} 个，内部强连通分量 {} 个，未覆盖道路 {} 条，{}。',
                   kind, stats['weak_components'], stats['core_components'], stats['off_corridor'],
                   {'pass': '检查通过', 'advisory': f"局部通行受限，示例 {stats['affected_edges']}",
                    'review_required': f"需复核，相关道路 {stats['affected_edges']}"}[stats['status']])
    report['status'] = _quality((report['connectivity'], diagnostic))
    logger.info('[路网校验] 结构、通行权限及 SUMO 加载通过，节点 {} 个，可用道路 {} 条。',
                statistics['nodes'], statistics['edges'])
    if diagnostic['status'] == 'pass':
        logger.info('[路径探测] duarouter 完成 {} 组分层路径探测，全部返回有效路线。', diagnostic['routed'])
    else:
        detail = diagnostic.get('reason') or diagnostic.get('log') or diagnostic.get('error') or '路由文件未返回完整结果'
        failure = next((p for p in probes.values() if p['status'] != 'routed'), None)
        reason = next((line for line in detail.splitlines() if 'Error:' in line), detail.splitlines()[0])
        if diagnostic['timeout_count']:
            reason = '路由工具超过探测时限'
        elif failure and failure['status'] == 'unreachable':
            reason = '当前车型没有可用的转向路径'
        elif failure and failure['status'] == 'invalid_endpoint':
            reason = '出发或到达道路不存在或禁止当前车型通行'
        if failure:
            reason = f"{failure['vehicle_class']} {failure['origin']} → {failure['destination']}，{reason}"
        emit = logger.info if diagnostic['status'] == 'advisory' else logger.warning
        emit('[路径探测] 提交 {} 组，成功 {} 组，不可达 {} 组，端点无效 {} 组，{} 组未确认（工具错误 {}，超时 {}）。{}',
                       diagnostic['submitted'], diagnostic['routed'], diagnostic['unreachable'],
                       diagnostic['invalid_endpoint'], diagnostic['unresolved'], diagnostic['tool_error'],
                       diagnostic['timeout_count'], reason[:300])
        logger.debug('[路径诊断] {}', detail)
    logger.debug('[路径明细] {}', diagnostic['probes'])
    return report
