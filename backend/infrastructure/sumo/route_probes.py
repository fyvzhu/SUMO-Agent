"""Bounded native routing, with evidence for individual trip IDs."""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from collections import Counter

from .network_topology import PROBE_SEED

NO_ROUTE = re.compile(r"No connection between edge '([^']+)' and edge '([^']+)'")
COUNT_SEMANTICS = (
    'submitted counts unique trips; tested = routed + unreachable + invalid_endpoint; '
    'failed = unreachable + invalid_endpoint; unresolved includes tool_error, timeout '
    'and unattempted trips. Retries do not add trips.'
)


def _returned(path, probes):
    if not path.is_file():
        return set()
    found, duplicates = set(), set()
    try:
        for _, vehicle in ET.iterparse(path):
            if vehicle.tag != 'vehicle':
                continue
            identifier = vehicle.get('id')
            if identifier in found:
                duplicates.add(identifier)
            probe = probes.get(identifier)
            route = vehicle.find('route')
            if probe and route is not None:
                edges = route.get('edges', '').split()
                if edges and edges[0] == probe['origin'] and edges[-1] == probe['destination']:
                    found.add(identifier)
            vehicle.clear()
    except ET.ParseError:
        # A stopped process can leave complete vehicles before a truncated XML tail.
        pass
    return found - duplicates


async def diagnose(router, net, directory, probes, tool, *, unavailable=None):
    async def batch(items, name, timeout):
        source = directory / f'{name}.trips.xml'
        target = directory / f'{name}.rou.xml'
        trips = ET.Element('routes')
        kinds = sorted({p['vehicle_class'] for p in items.values()})
        for kind in kinds:
            ET.SubElement(trips, 'vType', id='type_' + kind, vClass=kind)
        for identifier, p in items.items():
            ET.SubElement(trips, 'trip', id=identifier, type='type_' + p['vehicle_class'],
                          depart='0', **{'from': p['origin'], 'to': p['destination']})
        ET.ElementTree(trips).write(source, encoding='utf-8', xml_declaration=True)
        result = await tool([str(router), '--net-file', str(net), '--route-files', str(source),
                             '--output-file', str(target), '--seed', str(PROBE_SEED),
                             '--ignore-errors', 'false', '--repair', 'false', '--no-step-log', 'true',
                             '--xml-validation', 'never'], directory, name, timeout=timeout)
        returned = _returned(target, items)
        errors = result.get('log') or result.get('error', '')
        failures = set(NO_ROUTE.findall(errors))
        # A message identifying just two edges is ambiguous across vehicle classes.
        missing = Counter((p['origin'], p['destination']) for i, p in items.items() if i not in returned)
        for i, p in items.items():
            od = (p['origin'], p['destination'])
            if i in returned:
                status = 'routed'
            elif od in failures and missing[od] == 1:
                status = 'unreachable'
            elif result.get('timeout'):
                status = 'timeout'
            elif (len(items) == 1 and ('not known' in errors or 'not allowed' in errors)
                  and any(f"'{edge}'" in errors for edge in od)):
                status = 'invalid_endpoint'
            elif not failures and result['status'] == 'fail' and not returned:
                status = 'tool_error'
            else:
                status = 'unresolved'
            p['status'] = status
        return result

    diagnostic = {'status': 'review_required', 'log': '', 'reason': '没有可用的跨道路起终点组合'}
    completed = False
    retries = []
    if unavailable:
        diagnostic['reason'] = unavailable
        for probe in probes.values():
            probe['status'] = 'tool_error'
    elif probes:
        diagnostic = await batch(probes, 'duarouter', 30)
        completed = diagnostic['status'] == 'pass'
        # Limit total retry time. Never re-run a global timeout or binary error for every trip.
        deadline = asyncio.get_running_loop().time() + 8
        for identifier, p in probes.items():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            if p['status'] == 'unresolved' and len(probes) > 1:
                result = await batch({identifier: p}, identifier, min(remaining, 3))
                retries.append(dict(id=identifier, status=p['status'], log=result.get('log', '')[-1000:]))
                if p['status'] == 'timeout':
                    break
    counts = Counter(p['status'] for p in probes.values())
    failed = counts['invalid_endpoint'] + counts['unreachable']
    tested = counts['routed'] + failed
    ok = bool(probes) and completed and counts['routed'] == len(probes)
    status = 'pass' if ok else 'review_required'
    # A confirmed restriction is informative only when every sampled class also
    # has a usable route. Missing tool results and invalid endpoints stay visible.
    if counts['unreachable'] and counts['unreachable'] + counts['routed'] == len(probes):
        routed_classes = {p['vehicle_class'] for p in probes.values() if p['status'] == 'routed'}
        if all(p['vehicle_class'] in routed_classes for p in probes.values()):
            status = 'advisory'
    diagnostic.update(status=status, submitted=len(probes),
                      tested=tested, routed=counts['routed'], failed=failed,
                      invalid_endpoint=counts['invalid_endpoint'], unreachable=counts['unreachable'],
                      timeout_count=counts['timeout'], tool_error=counts['tool_error'],
                      unresolved=len(probes)-tested, batch_completed=completed,
                      count_semantics=COUNT_SEMANTICS, strict=True, seed=PROBE_SEED,
                      probes=list(probes.values()), retries=retries)
    return diagnostic
