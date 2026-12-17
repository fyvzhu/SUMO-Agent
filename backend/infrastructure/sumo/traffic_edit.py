"""Deterministic previews and edits of explicit SUMO demand."""
from __future__ import annotations

import asyncio
import random
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from copy import deepcopy
from fractions import Fraction
from functools import cache
from itertools import chain, count
from pathlib import Path

from backend.infrastructure.logging import logger
from .traffic_catalog import DemandCatalog, load_catalog, match_road, permission_error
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
        if kind in shares or pct < 0 or pct > 100:
            raise ValueError('车型不可重复，比例须在 0% 至 100% 之间。')
        shares[kind] = pct
    remaining = 100 - sum(shares.values())
    other = {kind: size for kind, size in current.items() if kind not in shares}
    if remaining < 0 or (remaining and not other):
        raise ValueError('车型占比总和须为 100%，不足的部分只能分给未指定的已有车型。')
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
        # Whole copies first, then sample a fractional remainder without replacement.
        whole, extra = divmod(added, len(pool))
        for v in chain(pool * whole, self.rng.sample(pool, extra)):
            element = deepcopy(v.element)
            element.set('id', self._id('edit'))
            if kind and kind != v.vclass:
                element.set('type', self._type(kind))
            self.added.append((v.depart, element))

    def _add(self):
        size = number(self.options.get('count'), '新增车辆数', integer=True, positive=True)
        self._budget(size)
        kind = self.options.get('vehicle_class')
        if self.op == 'add_vehicles':
            pool = self.catalog.vehicles
            if kind:
                kind = _kind(kind)
                pool = [v for v in pool if not permission_error(self.catalog.net, v, kind)]
            self._copy(pool, size, kind)
            return f'复用已有路线和出发时刻，新增 {size} 辆车（{kind or "沿用原车型"}）。'
        kind = _kind(kind or 'passenger')
        begin = number(self.options.get('begin', 0), '开始时间')
        end = number(self.options.get('end', 3600), '结束时间')
        if begin < 0 or begin >= end:
            raise ValueError('开始时间须非负，结束时间须晚于开始时间。')
        net = self.catalog.net
        endpoints = []
        for key in ('origin', 'destination'):
            ids = match_road(self.catalog, self.options.get(key))
            if len(ids) != 1:
                raise ValueError('起终点道路名称对应多个路段，请指定方向明确的 Edge ID。')
            edge = net.getEdge(next(iter(ids)))
            if not edge.allows(kind):
                raise ValueError(f'道路 {edge.getID()} 不允许 {kind} 通行。')
            endpoints.append(edge)
        path, _ = net.getShortestPath(*endpoints, vClass=kind)
        if not path:
            raise ValueError(f'指定起终点对 {kind} 不可达，请核对道路方向与通行权限。')
        edges = ' '.join(edge.getID() for edge in path)
        for i in range(size):
            depart = round(begin + (end - begin) * (i / size), 6)
            if not begin <= depart < end:
                raise ValueError('当前发车时段精度不足，请调整起止时间或新增车辆数。')
            item = ET.Element('vehicle', id=self._id('edit'), type=self._type(kind), depart=f'{depart:.6f}',
                              departLane='best')
            ET.SubElement(item, 'route', edges=edges)
            self.added.append((depart, item))
        origin, destination = (e.getID() for e in endpoints)
        self.meta.update(origin=origin, destination=destination, begin=begin, end=end, vehicle_class=kind)
        return f'从 {origin} 到 {destination}，在 [{begin:g}, {end:g}) 秒内等间隔新增 {size} 辆 {kind}。'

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
        for v in self.rng.sample(pool, attempted):
            item = deepcopy(v.element)
            old = named[item.get('route')] if 'route' in item.attrib else item.find('route')
            # A stop or mandatory waypoint cannot silently disappear during detours.
            if item.find('stop') is not None or old.find('stop') is not None or item.get('via'):
                continue
            edges = route(v.origin, v.destination, v.vclass)
            if not edges:
                continue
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
        self.meta.update(matched_count=len(pool), attempted_count=attempted, failed_count=attempted - changed,
                         road=road, percentage=pct, matched_edges=sorted(ids))
        return (f'途经“{road}”的 {len(pool)} 辆车中，选取 {pct:g}%（{attempted} 辆）尝试绕行，'
                f'保留起终点与出发时间。可绕行 {changed} 辆，无法绕行 {attempted - changed} 辆保留原路线。')

    def plan(self):
        if any(v.depart is None for v in self.catalog.vehicles):
            raise ValueError('存在触发式出发车辆，修改前请先确定出发时间。')
        if not self.before and self.op != 'append_od':
            raise ValueError('当前车流为空，请通过指定起终点新增车辆。')
        operations = {'add_vehicles': self._add, 'append_od': self._add, 'scale_global': self._scale,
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
    result.update(validated=True, output_sha256=actual.demand_sha256,
                  validation=dict(sumo_load='pass', simulation_executed=False))
    logger.info('[车流修改] {} 校验通过，车辆数 {} → {}，变更 {} 辆。',
                edit.op, edit.before, len(actual.vehicles), result['changed_count'])
    return result
