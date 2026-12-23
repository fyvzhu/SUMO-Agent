"""Deterministic previews and edits of explicit SUMO demand."""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from copy import deepcopy
from fractions import Fraction
from functools import cache
from itertools import chain, count
from .traffic_common import conditional_poisson
from pathlib import Path

from backend.domain.validation import combination, InputError
from backend.infrastructure.logging import logger
from .traffic_catalog import CLASS_NAMES, DemandCatalog, load_catalog, match_road, permission_error
from .traffic_common import load_sumo_lib
from .traffic_io import number


def _round(value):
    return int(value + Fraction(1, 2))


def _kind(value):
    if value not in ('passenger', 'bus', 'truck', 'bicycle'):
        raise ValueError('请指定有效车型 passenger、bus、truck 或 bicycle。')
    return value


def _targets(current, mix):
    """Largest remainders, including proportional shares for unmentioned classes."""
    if not mix:
        raise ValueError('请提供目标车型及百分比。')
    shares = {}
    for item in mix:
        kind = _kind(item.get('vehicle_class'))
        pct = Fraction(str(number(item.get('percentage'), '车型百分比')))
        if kind in shares:
            raise combination('duplicate_class', ['vehicle_mix'], '车型不可重复，比例须在 0% 至 100% 之间。')
        if pct < 0 or pct > 100:
            raise InputError('E05', 'invalid_share', ['vehicle_mix'], '比例须在 0% 至 100% 之间。')
        shares[kind] = pct
    remaining = 100 - sum(shares.values())
    other = {kind: size for kind, size in current.items() if kind not in shares}
    if remaining < 0 or (remaining and not other):
        raise combination('mix_total', ['vehicle_mix'], '车型占比总和须为 100%，不足的部分只能分给未指定的已有车型。')
    total_other = sum(other.values())
    for kind, size in other.items():
        shares[kind] = remaining * size / total_other
    quotas = {kind: share * current.total() / 100 for kind, share in shares.items()}
    target = Counter({kind: int(quota) for kind, quota in quotas.items()})
    order = sorted(quotas, key=lambda kind: target[kind] - quotas[kind])
    for kind in order[:current.total() - target.total()]:
        target[kind] += 1
    return +target


def _assign(catalog, current, target, rng):
    """Augment assignments in batches, grouped by identical class permissions.

    A surplus may have to displace vehicles from a full class to reach a
    deficit. The residual path search allows these swaps without rerouting.
    """
    assigned = defaultdict(lambda: defaultdict(list))
    vehicles = list(catalog.vehicles)
    rng.shuffle(vehicles)
    for vehicle in vehicles:
        choices = tuple(kind for kind in target
                        if kind == vehicle.vclass or not permission_error(catalog.net, vehicle, kind))
        assigned[vehicle.vclass][choices].append(vehicle)
    balance = current.copy()
    balance.subtract(target)
    while any(value > 0 for value in balance.values()):
        queue = deque(k for k in balance if balance[k] > 0)
        parent = dict.fromkeys(queue)
        while queue:
            source = queue.popleft()
            if balance[source] < 0:
                break
            for choices, group in assigned[source].items():
                if group:
                    for dest in choices:
                        if dest not in parent:
                            parent[dest] = source, choices
                            queue.append(dest)
        else:
            raise ValueError('受路线或指定车道的通行权限限制，保留原路线无法达到该车型占比，请调整目标。')
        dest = source
        amount = -balance[dest]
        while parent[source]:
            source, choices = parent[source]
            amount = min(amount, len(assigned[source][choices]))
        amount = min(amount, balance[source])
        balance[source] -= amount
        balance[dest] += amount
        while parent[dest]:
            previous, choices = parent[dest]
            group = assigned[previous][choices]
            assigned[dest][choices].extend(group[-amount:])
            del group[-amount:]
            dest = previous
    return {v.id: kind for kind, groups in assigned.items() for group in groups.values()
            for v in group if v.vclass != kind}


def _avoid_routes(net, blocked):
    """Give sumolib's shortest path search a filtered view, keeping the net intact."""
    @cache
    class Edge:
        def __init__(self, edge):
            self.edge = edge

        def __getattr__(self, name):
            return getattr(self.edge, name)

        def getAllowedOutgoing(self, vClass):
            return {Edge(edge): turns for edge, turns in self.edge.getAllowedOutgoing(vClass).items()
                    if edge.getID() not in blocked}

    @cache
    def route(origin, destination, kind):
        if origin in blocked or destination in blocked:
            return ()
        path, _ = net.getShortestPath(Edge(net.getEdge(origin)), Edge(net.getEdge(destination)), vClass=kind)
        return tuple(edge.getID() for edge in path or ())

    return route


def _road_vehicles(catalog, road):
    ids = match_road(catalog, road)
    if any(not v.edges for v in catalog.vehicles):
        raise ValueError('车流含有路径尚未确定的 trip，请先完成路由再按道路修改。')
    vehicles = [v for v in catalog.vehicles if not ids.isdisjoint(v.edges)]
    if not vehicles:
        raise ValueError(f'没有车辆经过道路“{road}”。')
    return ids, vehicles


def _describe(mix):
    return '、'.join(f'{kind} {n} 辆（{100*n/sum(mix.values()):.2f}%）' for kind, n in sorted(mix.items()))


def route_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class InsufficientVehicles(ValueError):
    """Keep the current filters when asking for a smaller number."""


class _Edit:
    """Keep a sparse set of replacements. Never mutate the catalog during preview."""

    def __init__(self, catalog, options):
        self.catalog = catalog
        self.options = options
        self.op = options.get('operation')
        seed = number(options.get('seed', 42), '随机种子', integer=True)
        self.rng = random.Random(seed)
        self.before = len(catalog.vehicles)
        self.meta = dict(operation=self.op, seed=seed, before_count=self.before)
        self.removed = set()
        self.replacements = {}
        self.blocked = {}
        self.added = []
        self.new_types = []
        self.taken = {e.get('id') for e in catalog.root if e.get('id')}
        self.ids = count(1)
        self.types = {v.get('vClass', 'passenger'): v.get('id') for v in catalog.root.findall('vType')}

    def _id(self, prefix):
        while (value := f'{prefix}_{next(self.ids)}') in self.taken:
            pass
        self.taken.add(value)
        return value

    def _type(self, kind):
        if kind not in self.types:
            self.types[kind] = self._id('edit_' + kind)
            self.new_types.append(ET.Element('vType', id=self.types[kind], vClass=kind))
        return self.types[kind]

    def _budget(self, added):
        if self.before + added > self.catalog.max_vehicles:
            raise ValueError(f'修改后车辆数超过当前预算 {self.catalog.max_vehicles}，请降低新增数量或缩放倍数。')

    def _copy(self, pool, added, kind=None):
        self._budget(added)
        if not pool:
            raise ValueError('没有可复用且允许目标车型通行的车辆路线，请指定起终点新增车流。')
        mix = Counter()
        # Whole copies first, then sample a fractional remainder without replacement.
        whole, extra = divmod(added, len(pool))
        for v in chain(pool * whole, self.rng.sample(pool, extra)):
            element = deepcopy(v.element)
            element.set('id', self._id('edit'))
            if kind and kind != v.vclass:
                element.set('type', self._type(kind))
            self.added.append((v.depart, element))
            mix[kind or v.vclass] += 1
        return mix

    def _adjust(self):
        size = number(self.options.get('count'), '调整车辆数', integer=True, positive=True)
        direction = self.options.get('direction')
        if direction not in ('increase', 'decrease'):
            raise ValueError('请选择增加或减少车辆。')
        adding = direction == 'increase'
        kind = self.options.get('vehicle_class')
        od = self.op == 'adjust_od'
        if kind == 'all' and not adding:
            kind = None
        elif od or kind is not None:
            kind = _kind(kind)
        self.meta.update(direction=direction, vehicle_class=kind)
        pool = self.catalog.vehicles
        if adding:
            self._budget(size)
        scope = ''
        if od:
            begin = number(self.options.get('begin'), '开始时间')
            end = number(self.options.get('end'), '结束时间')
            if begin < 0 or begin >= end:
                raise ValueError('开始时间须非负，结束时间须晚于开始时间。')
            origin, destination = self._endpoint('origin'), self._endpoint('destination')
            self.meta.update(origin=origin, destination=destination, window_begin=begin, window_end=end)
            scope = f'起点道路：{origin}\n终点道路：{destination}\n发车时段：[{begin:g}, {end:g}) 秒\n'
            if adding:
                self._add_od(origin, destination, kind, size, begin, end)
                self.meta.update(arrival_process='conditional_poisson', adjusted_mix={kind: size})
                return (scope + f'新增车辆数量：{size} 辆\n车辆类别：{CLASS_NAMES[kind]}（{kind}）'
                        '\n发车方式：条件泊松发车，数量固定，发车时间随机。')
            pool = [v for v in pool if v.origin == origin and v.destination == destination
                    and begin <= v.depart < end]
        if adding:
            if kind:
                pool = [v for v in pool if not permission_error(self.catalog.net, v, kind)]
            mix = self._copy(pool, size, kind)
            scope = '复用已有路线和出发时刻，'
        else:
            if kind:
                pool = [v for v in pool if v.vclass == kind]
            label = CLASS_NAMES[kind] if kind else '全部车型'
            self.meta.update(matched_count=len(pool))
            if size > len(pool):
                raise InsufficientVehicles(
                    f'符合条件的车辆（{label}）只有 {len(pool)} 辆，无法减少 {size} 辆。'
                    '请重新指定减少数量或调整筛选条件。')
            selected = self.rng.sample(pool, size)
            self.removed.update(v.id for v in selected)
            mix = Counter(v.vclass for v in selected)
            scope += f'筛选车型：{label}，匹配 {len(pool)} 辆。\n'
        self.meta.update(adjusted_mix=dict(mix))
        breakdown = '、'.join(f'{CLASS_NAMES.get(k, k)} {n} 辆' for k, n in sorted(mix.items()))
        verb = '新增' if adding else '减少'
        return f'{scope}{verb} {size} 辆，其中{breakdown}。'

    def _endpoint(self, key):
        ids = match_road(self.catalog, self.options.get(key))
        if len(ids) != 1:
            raise ValueError('起终点道路名称对应多个路段，请指定方向明确的 Edge ID。')
        return next(iter(ids))

    def _add_od(self, origin, destination, kind, size, begin, end):
        net = self.catalog.net
        endpoints = [net.getEdge(edge) for edge in (origin, destination)]
        for edge in endpoints:
            if not edge.allows(kind):
                raise ValueError(f'道路 {edge.getID()} 不允许 {kind} 通行。')
        path, _ = net.getShortestPath(*endpoints, vClass=kind)
        if not path:
            raise ValueError(f'指定起终点对 {kind} 不可达，请核对道路方向与通行权限。')
        edges = ' '.join(edge.getID() for edge in path)
        for depart in conditional_poisson(self.rng, size, begin, end):
            item = ET.Element('vehicle', id=self._id('edit'), type=self._type(kind), depart=f'{depart:.3f}',
                              departLane='best')
            ET.SubElement(item, 'route', edges=edges)
            self.added.append((depart, item))

    def _scale(self):
        pool = self.catalog.vehicles
        label = '全部车辆'
        if self.op == 'scale_local':
            road = self.options.get('road')
            ids, pool = _road_vehicles(self.catalog, road)
            label = f'途经“{road}”的车辆（{len(ids)} 个路段，按车辆去重）'
            self.meta.update(road=road, matched_edges=sorted(ids))
        factor = number(self.options.get('factor'), '缩放倍数', positive=True)
        target = _round(len(pool) * Fraction(str(factor)))
        if target < len(pool):
            self.removed.update(v.id for v in self.rng.sample(pool, len(pool) - target))
        elif target > len(pool):
            self._copy(pool, target - len(pool))
        self.meta.update(matched_count=len(pool), target_count=target, factor=factor)
        return f'{label}按 {factor:g} 倍调整，由 {len(pool)} 辆变为 {target} 辆。'

    def _mix(self):
        if any(not v.edges for v in self.catalog.vehicles):
            raise ValueError('车流含有未确定路径的 trip，无法保证车型调整后保留原路线。')
        current = Counter(v.vclass for v in self.catalog.vehicles)
        mix = self.options.get('vehicle_mix')
        target = _targets(current, mix)
        changes = _assign(self.catalog, current, target, self.rng)
        for v in self.catalog.vehicles:
            if v.id in changes:
                item = deepcopy(v.element)
                item.set('type', self._type(changes[v.id]))
                self.replacements[v.id] = item
        self.meta.update(before_mix=dict(current), after_mix=dict(target))
        request = '、'.join(f"{row['vehicle_class']} {row['percentage']}%" for row in mix)
        return (f'目标占比为 {request}，其余车型按原比例分配。保留车辆 ID、出发时间和路线。'
                f'\n原车型分布为 {_describe(current)}。\n调整后为 {_describe(target)}。')

    def _reroute(self):
        road = self.options.get('road')
        ids, pool = _road_vehicles(self.catalog, road)
        pct = number(self.options.get('percentage'), '绕行百分比', positive=True)
        if pct > 100:
            raise ValueError('绕行百分比不能超过 100%。')
        attempted = _round(Fraction(str(pct)) * len(pool) / 100)
        route = _avoid_routes(self.catalog.net, ids)
        named = {e.get('id'): e for e in self.catalog.root.findall('route')}
        feasible = []
        for v in pool:
            item = v.element
            old = named[item.get('route')] if 'route' in item.attrib else item.find('route')
            if v.origin in ids or v.destination in ids:
                self.blocked[v.id] = '目标道路是起点或终点'
            elif item.find('stop') is not None or old.find('stop') is not None or item.get('via'):
                self.blocked[v.id] = '保留指定停靠或必经道路'
            elif edges := route(v.origin, v.destination, v.vclass):
                feasible.append((v, edges))
            else:
                self.blocked[v.id] = '避开目标道路后无该车型可通行的替代路线'
        for v, edges in self.rng.sample(feasible, min(attempted, len(feasible))):
            item = deepcopy(v.element)
            old = named[item.get('route')] if 'route' in item.attrib else item.find('route')
            replacement = deepcopy(old)
            replacement.set('edges', ' '.join(edges))
            for key in ('id', 'cost', 'exitTimes', 'routeLength'):
                replacement.attrib.pop(key, None)
            if 'route' in item.attrib:
                del item.attrib['route']
            else:
                item.remove(old)
            item.insert(0, replacement)
            self.replacements[v.id] = item
        changed = len(self.replacements)
        reasons = Counter(self.blocked.values())
        self.meta.update(matched_count=len(pool), attempted_count=attempted, failed_count=attempted - changed,
                         feasible_count=len(feasible), blocked_count=len(self.blocked), reasons=dict(reasons),
                         road=road, percentage=pct, matched_edges=sorted(ids))
        logger.info('[绕行筛选] 途经 {} 辆，目标 {} 辆，可绕行 {} 辆，选中 {} 辆，受限原因 {}。',
                    len(pool), attempted, len(feasible), changed, dict(reasons))
        lines = [f'途经“{road}”的车辆共 {len(pool)} 辆，目标绕行 {pct:g}%（{attempted} 辆）。',
                 f'可绕行 {len(feasible)} 辆，本次选中 {changed} 辆（{changed / len(pool):.2%}），保留起终点、车型与出发时间。']
        if reasons:
            lines.append(f'无法绕行 {len(self.blocked)} 辆，保留原路线。' +
                         '、'.join(f'{reason} {n} 辆' for reason, n in reasons.items()) + '。')
        if changed < attempted:
            lines.append(f'未达目标，最多可绕行 {changed / len(pool):.2%}，比目标少 {attempted - changed} 辆。')
        return '\n'.join(lines)

    def route_view(self, actual=None):
        """Group identical paths. Bind the selection to exact IDs and departure times."""
        groups = defaultdict(Counter)
        selection = hashlib.sha256()
        output = {v.id:v for v in actual.vehicles} if actual else None

        def collect(vid, depart, kind, before, element, reason=''):
            after = tuple(element.find('route').get('edges').split()) if element is not None else ()
            if output is not None:
                row = output.get(vid)
                if vid in self.removed:
                    if row is not None:
                        raise ValueError('应减少的车辆仍存在，已停止发布。')
                elif not row or (row.edges, row.vclass, row.depart) != (after or before, kind, depart):
                    raise ValueError('实际车辆路线、车型或发车时间与预览不一致，已停止发布。')
                elif after:
                    after = row.edges
            selection.update(json.dumps([vid, depart, kind, before, after, reason]).encode())
            groups[before, after, reason][kind] += 1

        for v in self.catalog.vehicles:
            if v.id in self.removed or v.id in self.replacements or v.id in self.blocked:
                collect(v.id, v.depart, v.vclass, v.edges, self.replacements.get(v.id), self.blocked.get(v.id, ''))
        for depart, element in self.added:
            collect(element.get('id'), depart, self.meta['vehicle_class'], (), element)
        rows = [dict(before=list(old), after=list(new), reason=reason, count=sum(mix.values()), mix=dict(mix))
                for (old, new, reason), mix in groups.items()]
        rows.sort(key=lambda g: (bool(g['reason']), -g['count'], g['before'], g['after']))
        fields = ('operation', 'direction', 'origin', 'destination', 'window_begin', 'window_end',
                  'matched_edges', 'matched_count', 'feasible_count', 'changed_count', 'blocked_count')
        return {**{k:self.meta[k] for k in fields if k in self.meta}, 'groups':rows,
                'selection_sha256':selection.hexdigest()}

    def plan(self):
        if any(v.depart is None for v in self.catalog.vehicles):
            raise ValueError('存在触发式出发车辆，修改前请先确定出发时间。')
        if not self.before and self.op != 'adjust_od':
            raise ValueError('当前车流为空，请通过指定起终点新增车辆。')
        operations = {'adjust_vehicles': self._adjust, 'adjust_od': self._adjust, 'scale_global': self._scale,
                      'scale_local': self._scale, 'redistribute_vehicle_mix': self._mix, 'reroute': self._reroute}
        if self.op not in operations:
            raise ValueError('不支持的车流修改操作。')
        details = operations[self.op]()
        after = self.before + len(self.added) - len(self.removed)
        changed = len(self.added) + len(self.removed) + len(self.replacements)
        self.meta.update(vehicle_count=after, changed_count=changed,
                         text=f'{details}\n车辆总数由 {self.before} 辆变为 {after} 辆，变更 {changed} 辆。')
        if not changed:
            raise ValueError(self.meta['text'] + ' 本次没有可应用的变化，请调整参数。')
        if self.op in ('adjust_od', 'reroute'):
            self.meta['route_view'] = self.route_view()
            digest = route_digest(self.meta['route_view'])
            if self.options.get('route_plan_sha256', digest) != digest:
                raise ValueError('车辆或路线计划已变化，请重新确认。')
            self.meta['route_plan_sha256'] = digest
        return self.meta

    def output(self, runtime):
        root = ET.Element('routes', self.catalog.root.attrib)
        root.extend(self.new_types)
        records = []
        vehicles = iter(self.catalog.vehicles)
        parse_time = load_sumo_lib(runtime).miscutils.parseTime
        for item in self.catalog.root:
            if item.tag in ('vehicle', 'trip'):
                v = next(vehicles)
                if v.id not in self.removed:
                    records.append((v.depart, self.replacements.get(v.id, v.element)))
            elif item.tag in ('person', 'container') and 'depart' in item.attrib:
                # Keep unrelated departures interleaved, including equal times.
                depart = parse_time(item.get('depart'))
                if depart is None:
                    depart = records[-1][0] if records else 0
                records.append((depart, item))
            else:
                root.append(item)
        records.extend(self.added)
        records.sort(key=lambda pair: pair[0])
        root.extend(item for _, item in records)
        return root


def preview_edit(catalog: DemandCatalog, options: dict) -> dict:
    return _Edit(catalog, options).plan()


def _verify_changes(edit, actual):
    """Re-read the output, including every vehicle outside the selected subset."""
    before = {v.id: v for v in edit.catalog.vehicles}
    after = {v.id: v for v in actual.vehicles}
    added = {item.get('id') for _, item in edit.added}
    if (len(after) != len(actual.vehicles) or before.keys() - after.keys() != edit.removed
            or after.keys() - before.keys() != added):
        raise ValueError('实际新增或删除的车辆 ID 与修改计划不符')
    avoided = set(edit.meta.get('matched_edges', []))
    for vid in before.keys() & after.keys():
        old, new = before[vid], after[vid]
        changed = vid in edit.replacements
        if (old.depart, old.origin, old.destination) != (new.depart, new.origin, new.destination):
            raise ValueError('存量车辆出发时间或起终点意外改变')
        if changed and edit.op == 'reroute':
            if not avoided.intersection(old.edges) or not new.edges or avoided.intersection(new.edges):
                raise ValueError('绕行目标或实际路线与避让道路不符')
        elif new.edges != old.edges:
            raise ValueError('非绕行车辆路线意外改变')
        if changed and edit.op == 'redistribute_vehicle_mix':
            if new.type_id != edit.replacements[vid].get('type'):
                raise ValueError('实际车型与分配计划不符')
        elif (old.vclass, old.type_id) != (new.vclass, new.type_id):
            raise ValueError('非车型调整对象的车型意外改变')


async def edit_demand(catalog: DemandCatalog, options: dict, output_file, runtime) -> dict:
    """Write exclusively to the caller's staging path and validate those exact bytes."""
    await asyncio.to_thread(catalog.check_sources)
    edit = _Edit(catalog, options)
    result = await asyncio.to_thread(edit.plan)
    target = Path(output_file)
    with target.open('xb') as stream:
        ET.ElementTree(edit.output(runtime)).write(stream, encoding='utf-8', xml_declaration=True)
    actual = await load_catalog(catalog.network_file, target, runtime)
    await asyncio.to_thread(catalog.check_sources)
    if (actual.network_sha256 != catalog.network_sha256 or len(actual.vehicles) != result['vehicle_count']
            or ('after_mix' in result and Counter(v.vclass for v in actual.vehicles) != result['after_mix'])):
        raise ValueError('修改后的路网、车辆数或车型分布与预览不一致，已停止发布。')
    await asyncio.to_thread(_verify_changes, edit, actual)
    if 'route_view' in result:
        result['route_view'] = await asyncio.to_thread(edit.route_view, actual)
        if route_digest(result['route_view']) != result['route_plan_sha256']:
            raise ValueError('实际路线与确认计划不一致，已停止发布。')
    if 'adjusted_mix' in result:
        delta = Counter(v.vclass for v in actual.vehicles)
        delta.subtract(v.vclass for v in catalog.vehicles)
        sign = 1 if result['direction'] == 'increase' else -1
        if delta != Counter({k: sign * n for k, n in result['adjusted_mix'].items()}):
            raise ValueError('实际增减车型与预览不一致，已停止发布。')
        logger.info('[车流增减] 方向 {}，车型及数量 {}，发车方式 {}。',
                    result['direction'], result['adjusted_mix'], result.get('arrival_process', '沿用原发车时刻'))
    departures = [v.depart for v in actual.vehicles if v.depart is not None]
    if departures:
        result.update(begin=min(departures), end=max(departures))
    result.update(validated=True, output_sha256=actual.demand_sha256,
                  validation=dict(sumo_load='pass', simulation_executed=False))
    logger.info('[车流修改] {} 校验通过，车辆数 {} → {}，变更 {} 辆。',
                edit.op, edit.before, len(actual.vehicles), result['changed_count'])
    return result
