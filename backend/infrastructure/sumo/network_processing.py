"""Transactional SUMO connection repair and largest passenger connected core.

Source copies and attempt manifests live in the configured workspace (never in
the published output directory). Native tools run only on temporary candidates.
Weak connectivity follows explicit, permitted lane movements, as in ASTRA's
core/connectivity.py. It does not establish strong routeability or field truth.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import shutil
import tempfile
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from backend.config.config import settings
from backend.infrastructure.logging import logger
from .environment import find_netconvert
from .process_runner import run_process
from .validation import NetworkValidationError, _permits, inspect_network, validate_network


def _sha(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def _edges(root):
    return {e.get('id'): e for e in root.findall('edge')
            if e.get('function') != 'internal' and not e.get('id', '').startswith(':')}


def _lanes(edge):
    return {int(lane.get('index', str(i))): lane for i, lane in enumerate(edge.findall('lane'))}


def _key(connection):
    return (connection.get('from'), connection.get('to'), connection.get('fromLane'), connection.get('toLane'))


def _external_connections(root):
    return {_key(c): c for c in root.findall('connection') if not c.get('from', '').startswith(':')}


def _lane_pair(connection, edges):
    try:
        source, target = edges[connection.get('from')], edges[connection.get('to')]
        if source.get('to') != target.get('from'):
            return None
        a, b = int(connection.get('fromLane')), int(connection.get('toLane'))
        if a < 0 or b < 0:
            return None
        return _lanes(source)[a], _lanes(target)[b]
    except (KeyError, TypeError, ValueError):
        return None


def _components(root, edges, kind):
    graph = {key: set() for key, edge in edges.items() if any(_permits(lane, kind) for lane in edge.findall('lane'))}
    for connection in root.findall('connection'):
        a, b = connection.get('from'), connection.get('to')
        pair = _lane_pair(connection, edges)
        if a in graph and b in graph and pair and all(_permits(lane, kind) for lane in pair) and _permits(connection, kind):
            graph[a].add(b)
            graph[b].add(a)
    remaining, components = set(graph), []
    for start in sorted(graph):
        if start not in remaining:
            continue
        pending, found = [start], set()
        while pending:
            current = pending.pop()
            if current not in remaining:
                continue
            remaining.remove(current)
            found.add(current)
            pending.extend(graph[current] & remaining)
        components.append(found)
    return sorted(components, key=lambda values: (-len(values), min(values)))


def _patches(root, patch, vehicle_classes):
    edges, connections = _edges(root), _external_connections(root)
    additions, deletions, records = set(), set(), []
    for row in patch or []:
        if not isinstance(row, dict) or set(row) != {'from_edge', 'to_edge', 'from_lane', 'to_lane', 'action'}:
            raise ValueError('Connection patch requires from_edge, to_edge, from_lane, to_lane and action only')
        if row['action'] not in ('add', 'delete') or any(type(row[k]) is not int or row[k] < 0 for k in ('from_lane', 'to_lane')):
            raise ValueError('Connection action must be add/delete and lane indices nonnegative integers')
        if any(not isinstance(row[k], str) or row[k] not in edges for k in ('from_edge', 'to_edge')):
            raise ValueError('Connection patch references an unknown external edge')
        attrs = {'from': row['from_edge'], 'to': row['to_edge'], 'fromLane': str(row['from_lane']), 'toLane': str(row['to_lane'])}
        connection = ET.Element('connection', attrs)
        pair = _lane_pair(connection, edges)
        if pair is None:
            raise ValueError('Connection patch requires existing lanes at a shared junction')
        if row['action'] == 'add' and not any(all(_permits(lane, kind) for lane in pair) for kind in vehicle_classes):
            raise ValueError('Connection patch lanes have no common requested vehicle permission')
        key = _key(connection)
        if key in additions or key in deletions:
            raise ValueError('Duplicate or conflicting connection patch')
        (additions if row['action'] == 'add' else deletions).add(key)
        if row['action'] == 'delete' and key not in connections:
            raise ValueError('Deleted connection is absent from source network')
        records.append((row['action'], attrs))
    return additions, deletions, records


def _semantic(element):
    return element.tag, tuple(sorted(element.attrib.items())), tuple(_semantic(child) for child in element)


def _preserve_attributes(source, candidate):
    """Keep named/custom metadata native netconvert omits; leave derived geometry native."""
    original = _edges(source)
    for edge_id, edge in _edges(candidate).items():
        before = original[edge_id]
        for key, value in before.attrib.items():
            if key not in {'shape', 'length'}:
                edge.set(key, value)
        existing_params = {p.get('key') for p in edge.findall('param')}
        for param in before.findall('param'):
            if param.get('key') not in existing_params:
                edge.append(ET.fromstring(ET.tostring(param)))
        for index, lane in _lanes(edge).items():
            prior = _lanes(before)[index]
            for key, value in prior.attrib.items():
                if key not in {'shape', 'length'}:
                    lane.set(key, value)
            existing_lane_params = {p.get('key') for p in lane.findall('param')}
            for param in prior.findall('param'):
                if param.get('key') not in existing_lane_params:
                    lane.append(ET.fromstring(ET.tostring(param)))


def _verify_rebuild(source, candidate, expected_connections, keep=None):
    before, after = _edges(source), _edges(candidate)
    if set(after) != (set(before) if keep is None else set(keep)):
        raise RuntimeError('Native conditioning changed unexpected external edge IDs')
    actual = _external_connections(candidate)
    expected = {key for key in expected_connections if key[0] in after and key[1] in after}
    if set(actual) != expected:
        raise RuntimeError('Native conditioning changed turns beyond the authorized patch/core')
    prior_connections = _external_connections(source)
    for key in expected & prior_connections.keys():
        for attribute in ('allow', 'disallow', 'tl', 'linkIndex', 'linkIndex2'):
            if prior_connections[key].get(attribute) != actual[key].get(attribute):
                raise RuntimeError(f'Native conditioning changed existing connection {attribute}')
    retained_tls = {c.get('tl') for c in actual.values() if c.get('tl')}
    prior_tls = {_semantic(t) for t in source.findall('tlLogic') if t.get('id') in retained_tls}
    if {_semantic(t) for t in candidate.findall('tlLogic')} != prior_tls:
        raise RuntimeError('Native conditioning changed unrelated traffic-light programs')
    _preserve_attributes(source, candidate)


async def _progress(callback, stage):
    if callback:
        result = callback(stage)
        if inspect.isawaitable(result):
            await result


def _save_history(path, report):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


async def condition_network(path: Path, vehicle_classes: list[str], sumo_home: str = '',
                            netconvert_binary: str = 'netconvert', backup_root: Path | None = None,
                            progress=None, connection_patch: list[dict] | None = None,
                            extract_core: bool = True) -> dict:
    """Condition a trusted unpublished candidate, preserving source and attempt history.

    Existing executable-validator ``review_required`` route diagnostics are kept
    in the private report. Structure and native SUMO loading must pass before
    replacement. Failures/cancellation propagate and never replace ``path``.
    Requested non-passenger-only usable edges are retained alongside the passenger
    core; this intentionally may leave separate auxiliary modal components.

    Repair primitives are source-bound add/delete records with from_edge,
    to_edge, from_lane and to_lane. Automatic repair only removes objectively
    invalid external lane references; it never guesses missing legal movements.
    A native rebuild must retain the exact other movements and TLS programs.
    ``extract_core=False`` runs repair/validation without removing any edges.
    """
    path = Path(path).resolve(strict=True)
    if not vehicle_classes or any(not isinstance(kind, str) or not kind for kind in vehicle_classes):
        raise ValueError('At least one vehicle class is required')
    if connection_patch is not None and not isinstance(connection_patch, list):
        raise ValueError('Connection patch must be a list')
    if type(extract_core) is not bool:
        raise ValueError('extract_core must be a boolean')
    backup_root = Path(backup_root if backup_root is not None else settings.workspace_root / 'network_backups').resolve()
    backup_root.mkdir(parents=True, exist_ok=True)
    original_sha = _sha(path)
    backup = backup_root / f'{original_sha}.net.xml'
    try:
        with backup.open('xb') as target, path.open('rb') as source:
            shutil.copyfileobj(source, target)
    except FileExistsError:
        pass
    if _sha(backup) != original_sha:
        raise RuntimeError('Network backup hash mismatch; source may have changed during backup')
    history = backup_root / f'{original_sha}.{uuid.uuid4().hex}.json'
    report = {'status': 'processing', 'original_sha256': original_sha, 'final_sha256': original_sha,
              'backup_file': str(backup), 'history_file': str(history),
              'started_at': datetime.now(timezone.utc).isoformat(),
              'connection_repair': {'status': 'not_needed', 'source_sha256': original_sha,
                  'requested_patch': connection_patch or [],
                  'counts': {'added': 0, 'deleted': 0, 'invalid_removed': 0}, 'logs': []},
              'connected_core': {'status': 'not_started'}, 'validation': {'status': 'not_started'}}
    _save_history(history, report)
    logger.debug('Network conditioning started source_sha256={}', original_sha)
    try:
        _, _, root = inspect_network(backup, vehicle_classes)
        additions, deletions, patches = _patches(root, connection_patch, vehicle_classes)
        original_edges = _edges(root)
        connections = _external_connections(root)
        invalid = {key for key, connection in connections.items() if _lane_pair(connection, original_edges) is None}
        expected = (set(connections) - invalid - deletions) | additions
        effective_patches = [(action, attrs) for action, attrs in patches
                             if action == 'delete' or _key(ET.Element('connection', attrs)) not in connections]
        with tempfile.TemporaryDirectory(prefix='conditioning-', dir=backup_root) as temporary:
            directory = Path(temporary)
            current = backup
            async def native(source, target, extra, label):
                command = [str(find_netconvert(netconvert_binary, sumo_home)), '--sumo-net-file', str(source),
                    '--output.street-names', 'true', '--output.original-names', 'true',
                    '--offset.disable-normalization', 'true', '--precision', '8',
                    *extra, '--output-file', str(target)]
                log_file = directory / f'{label}.log'
                record = {'stage': label, 'command': command, 'status': 'running'}
                report['connection_repair']['logs'].append(record)
                try:
                    async with asyncio.timeout(settings.skill_timeout_seconds):
                        record['log'] = await run_process(command, log_file)
                    record['status'] = 'pass'
                except BaseException:
                    record['status'] = 'fail'
                    record['log'] = log_file.read_text(encoding='utf-8', errors='replace') if log_file.is_file() else ''
                    raise
            if invalid or effective_patches:
                logger.info('[连接修复] 正在应用连接补丁，完成后将重新检查路口及车道连接。')
                await _progress(progress, 'repairing_connections')
                clean_root = ET.fromstring(ET.tostring(root))
                for connection in list(clean_root.findall('connection')):
                    if _key(connection) in invalid and not connection.get('from', '').startswith(':'):
                        clean_root.remove(connection)
                clean_source = directory / 'connection-source.net.xml'
                ET.ElementTree(clean_root).write(clean_source, encoding='utf-8', xml_declaration=True)
                plain = ET.Element('connections')
                # PlainXML replaces outgoing movements when adding a connection:
                # enumerate every retained source movement to preserve other turns.
                allowed_attrs = {'from', 'to', 'fromLane', 'toLane', 'allow', 'disallow', 'pass', 'keepClear',
                                 'contPos', 'visibility', 'speed', 'uncontrolled', 'tl', 'linkIndex', 'linkIndex2', 'shape', 'indirect', 'type'}
                effective_additions = additions - set(connections)
                for key in sorted(expected - effective_additions):
                    ET.SubElement(plain, 'connection', {k: v for k, v in connections[key].attrib.items() if k in allowed_attrs})
                for action, attributes in effective_patches:
                    if action == 'add':
                        ET.SubElement(plain, 'connection', attributes)
                    else:
                        ET.SubElement(plain, 'delete', attributes)
                patch_file = directory / 'repair.con.xml'
                ET.ElementTree(plain).write(patch_file, encoding='utf-8', xml_declaration=True)
                current = directory / 'repaired.net.xml'
                await native(clean_source, current, ['--connection-files', str(patch_file)], 'connection_repair')
                repaired_root = ET.parse(current).getroot()
                _verify_rebuild(root, repaired_root, expected)
                ET.ElementTree(repaired_root).write(current, encoding='utf-8', xml_declaration=True)
                root = repaired_root
                report['connection_repair'].update(status='applied', counts={
                    'added': len(additions - set(connections)), 'deleted': len(deletions), 'invalid_removed': len(invalid)})
            edges = _edges(root)
            basis = 'passenger' if any(any(_permits(lane, 'passenger') for lane in edge.findall('lane')) for edge in edges.values()) else vehicle_classes[0]
            components = _components(root, edges, basis)
            if not components:
                raise ValueError('Network has no usable connected component')
            keep = set(components[0]) if extract_core else set(edges)
            basis_inventory = set().union(*components)
            # Preserve dedicated auxiliary paths while applying the requested
            # passenger extraction to roads shared with other modes.
            if extract_core and len(vehicle_classes) > 1:
                for kind in vehicle_classes:
                    if kind != basis:
                        keep.update(key for key, edge in edges.items() if key not in basis_inventory
                                    and any(_permits(lane, kind) for lane in edge.findall('lane')))
            discarded = set(edges) - keep
            report['connected_core'] = {'status': ('applied' if discarded else 'not_needed') if extract_core else 'not_requested', 'basis': basis,
                'before_edges': len(edges), 'after_edges': len(keep), 'kept_edges': sorted(keep), 'discarded_edges': sorted(discarded),
                'components': [{'edges': len(component), 'representative_edge': min(component)} for component in components],
                'before_usable_edges_by_class': {kind: sum(any(_permits(lane, kind) for lane in edge.findall('lane'))
                    for edge in edges.values()) for kind in vehicle_classes},
                'after_usable_edges_by_class': {kind: sum(any(_permits(lane, kind) for lane in edges[key].findall('lane'))
                    for key in keep) for kind in vehicle_classes},
                'auxiliary_mode_edges_preserved': len(keep - components[0]),
                'policy': 'largest weak component by explicit permitted turns; preserve requested auxiliary modes'}
            if discarded:
                logger.info('[连通处理] 正在提取连通核心，完成后将重新校验保留道路及连接。')
                await _progress(progress, 'extracting_connected_core')
                keep_file = directory / 'keep-edges.txt'
                keep_file.write_text('\n'.join(sorted(keep)) + '\n', encoding='utf-8')
                candidate = directory / 'connected-core.net.xml'
                await native(current, candidate, ['--keep-edges.input-file', str(keep_file)], 'connected_core')
                core_root = ET.parse(candidate).getroot()
                _verify_rebuild(root, core_root, set(_external_connections(root)), keep)
                ET.ElementTree(core_root).write(candidate, encoding='utf-8', xml_declaration=True)
                current = candidate
            await _progress(progress, 'validating_conditioned_network')
            try:
                report['validation'] = await validate_network(current, vehicle_classes, sumo_home)
            except NetworkValidationError as exc:
                report['validation'] = exc.report
                raise
            if report['validation']['structure']['status'] != 'pass' or report['validation']['sumo_load']['status'] != 'pass':
                raise RuntimeError('Conditioned network did not pass required validation')
            report['final_sha256'] = _sha(current)
            # No await between source recheck and atomic replacement.
            if _sha(path) != original_sha:
                raise RuntimeError('Network source changed during conditioning')
            if current != backup:
                # Stage beside destination so replace remains atomic across volumes.
                descriptor, staged_name = tempfile.mkstemp(prefix='.conditioned-', suffix='.net.xml', dir=path.parent)
                os.close(descriptor)
                staged = Path(staged_name)
                try:
                    shutil.copyfile(current, staged)
                    os.replace(staged, path)
                finally:
                    staged.unlink(missing_ok=True)
            report['status'] = report['validation']['status']
        discarded = len(report['connected_core']['discarded_edges'])
        if discarded:
            logger.warning('[连通处理] 已提取可用路网核心，共移除 {} 条道路，详见处理记录。', discarded)
        logger.debug('Network conditioning completed source_sha256={} final_sha256={} discarded_edges={}',
                    original_sha, report['final_sha256'], len(report['connected_core']['discarded_edges']))
        return report
    except BaseException as exc:
        report['status'] = 'cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed'
        report['error'] = str(exc) or type(exc).__name__
        report['final_sha256'] = original_sha
        logger.debug('Network conditioning {} source_sha256={} error={}', report['status'], original_sha, report['error'])
        raise
    finally:
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        _save_history(history, report)
