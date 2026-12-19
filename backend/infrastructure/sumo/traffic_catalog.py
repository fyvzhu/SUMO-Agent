"""Read explicit SUMO demand and validate just the routes used by this file."""
from __future__ import annotations

import asyncio
import math
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process
from .traffic_common import load_sumo_lib
from .traffic_io import xml


CLASS_NAMES = {
    "passenger": "乘用车", "bus": "公交车", "truck": "货车", "bicycle": "自行车",
    "motorcycle": "摩托车", "taxi": "出租车", "delivery": "配送车", "coach": "长途客车",
    "trailer": "挂车", "emergency": "应急车辆", "evehicle": "电动车", "moped": "轻便摩托车",
}


@dataclass(frozen=True, slots=True)
class Vehicle:
    id: str
    depart: float | None
    edges: tuple[str, ...]
    vclass: str
    type_id: str
    origin: str
    destination: str
    element: ET.Element


@dataclass(frozen=True, slots=True)
class DemandCatalog:
    network_file: Path
    demand_file: Path
    network_sha256: str
    demand_sha256: str
    net: Any
    root: ET.Element
    vehicles: tuple[Vehicle, ...]
    max_vehicles: int

    def check_sources(self):
        if (_digest(self.network_file), _digest(self.demand_file)) != (self.network_sha256, self.demand_sha256):
            raise ValueError('路网或车流文件内容已变化，请重新选择并核对。')


def _digest(path):
    try:
        return file_sha256(path)
    except OSError as exc:
        logger.warning('[车流校验] 读取源文件失败，原因 {}。', exc)
        raise ValueError('路网或车流文件不可用，请重新提供。') from exc


def match_road(catalog: DemandCatalog, road: str) -> set[str]:
    """An ID takes priority. A street name can span multiple directed edges."""
    if not isinstance(road, str) or not road.strip():
        raise ValueError('请指定道路名称或 Edge ID。')
    road = road.strip()
    if catalog.net.hasEdge(road):
        return {road}
    ids = {edge.getID() for edge in catalog.net.getEdges()
           if any(road == part.strip() for part in edge.getName().split(';'))}
    if not ids:
        raise ValueError(f'路网中未找到道路“{road}”，请核对名称或 Edge ID。')
    return ids


def permission_error(net, vehicle: Vehicle, kind: str) -> str | None:
    """Check actual turns, endpoints and fixed lanes, without inferring trip usage."""
    trip = not vehicle.edges
    ids = vehicle.edges or (vehicle.origin, *vehicle.element.get('via', '').split(), vehicle.destination)
    previous = None
    for edge_id in ids:
        if not net.hasEdge(edge_id):
            return f'道路 {edge_id} 不存在'
        edge = net.getEdge(edge_id)
        if not edge.allows(kind):
            return f'道路 {edge_id} 不允许 {kind} 通行'
        if previous is not None:
            if trip:
                if not net.getShortestPath(previous, edge, vClass=kind)[0]:
                    return f'trip 的 {previous.getID()} 到 {edge_id} 对 {kind} 不可达'
            elif edge not in previous.getAllowedOutgoing(kind):
                return f'{previous.getID()} 到 {edge_id} 不连续或不允许 {kind} 转向'
        previous = edge
    for key, edge_id in (('departLane', vehicle.origin), ('arrivalLane', vehicle.destination)):
        lane = vehicle.element.get(key, '')
        if lane.isdecimal():
            lanes = net.getEdge(edge_id).getLanes()
            if int(lane) >= len(lanes) or not lanes[int(lane)].allows(kind):
                return f'指定车道 {edge_id}_{lane} 不存在或不允许 {kind} 通行'
    return None


def _records(root, lib):
    if root.tag != 'routes':
        raise ValueError('需要以 routes 为根节点的 SUMO 车流文件。')
    for tag in ('flow', 'routeDistribution', 'vTypeDistribution', 'personFlow', 'containerFlow'):
        if root.find('.//' + tag) is not None:
            raise ValueError(f'不支持未展开的 {tag}，请先转换为车型、路线明确的逐车记录。')
    if root.find('.//*/vehicle') is not None or root.find('.//*/trip') is not None:
        raise ValueError('请将嵌套车流展开为 routes 下的逐车记录。')
    types = {'DEFAULT_VEHTYPE': 'passenger', 'DEFAULT_BIKETYPE': 'bicycle',
             'DEFAULT_TAXITYPE': 'taxi', 'DEFAULT_RAILTYPE': 'rail'}
    types.update({item.get('id'): item.get('vClass', 'passenger') for item in root.findall('vType')})
    routes = {item.get('id'): item for item in root.findall('route')}
    seen = set()
    last_depart = 0
    for element in root:
        if element.tag not in ('vehicle', 'trip'):
            continue
        vid = element.get('id')
        if not vid:
            raise ValueError('车流文件中存在缺少 ID 的车辆。')
        if vid in seen:
            raise ValueError(f'车流文件中的车辆 ID {vid} 重复。')
        seen.add(vid)
        type_id = element.get('type', 'DEFAULT_VEHTYPE')
        if type_id not in types:
            raise ValueError(f'车辆 {vid} 引用了未定义的车型 {type_id}。')
        kind = types[type_id]
        if not lib.net.lane.is_vehicle_class(kind):
            raise ValueError(f'车辆 {vid} 的通行类别 {kind} 无效。')
        try:
            depart = lib.miscutils.parseTime(element.get('depart', ''))
        except (ValueError, TypeError) as exc:
            raise ValueError(f'车辆 {vid} 的出发时间无效。') from exc
        if depart is not None:
            if not math.isfinite(depart) or depart < last_depart:
                raise ValueError(f'车辆 {vid} 的出发时间无效或未按时间排序。')
            last_depart = depart
        if element.tag == 'trip':
            origin, destination = element.get('from'), element.get('to')
            if not origin or not destination:
                raise ValueError(f'trip {vid} 需要明确的起点和终点 Edge ID。')
            edges = ()
        else:
            if len(element.findall('route')) + int('route' in element.attrib) != 1:
                raise ValueError(f'车辆 {vid} 必须指定一条内嵌路线或一个已定义路线 ID。')
            route = routes.get(element.get('route')) if 'route' in element.attrib else element.find('route')
            if route is None or not route.get('edges', '').strip():
                raise ValueError(f'车辆 {vid} 未提供有效的内嵌路线或已定义路线 ID。')
            if route.get('repeat', '0') != '0' or any(k in element.attrib for k in ('departEdge', 'arrivalEdge')):
                raise ValueError(f'车辆 {vid} 使用了重复路线或部分路线，请先展开为实际经过的路段。')
            edges = tuple(route.get('edges').split())
            origin, destination = edges[0], edges[-1]
        yield Vehicle(vid, depart, edges, kind, type_id, origin, destination, element)


def _read(network, demand, runtime, lib, binary):
    net_sha, demand_sha = _digest(network), _digest(demand)
    root = xml(demand)
    try:
        net = lib.net.readNet(str(network))
    except (Exception, SystemExit) as exc:
        logger.warning('[车流校验] SUMO 路网解析失败，原因 {}。', exc)
        raise ValueError('无法解析 SUMO 路网，请检查 NET 文件。') from exc
    vehicles = tuple(_records(root, lib))
    catalog = DemandCatalog(network, demand, net_sha, demand_sha, net, root, vehicles,
                            getattr(runtime, 'traffic_max_vehicles', 100000))
    key = (net_sha, demand_sha, binary, binary.stat().st_mtime_ns)
    if key not in _validated:
        checked = set()
        for vehicle in vehicles:
            signature = (vehicle.edges, vehicle.origin, vehicle.destination, vehicle.vclass,
                         vehicle.element.get('via'), vehicle.element.get('departLane'), vehicle.element.get('arrivalLane'))
            if signature not in checked:
                reason = permission_error(net, vehicle, vehicle.vclass)
                if reason:
                    raise ValueError(f'路网与车流不匹配，车辆 {vehicle.id}，{reason}。')
                checked.add(signature)
    return catalog, key


# Cache validation evidence only. Parsed XML, paths and mutable nets stay request-local.
_validated = deque(maxlen=128)


async def load_catalog(network_file, demand_file, runtime) -> DemandCatalog:
    """Force SUMO to load even late departures; do not simulate congestion."""
    try:
        binary = find_binary('sumo', runtime.sumo_home)
        lib = load_sumo_lib(runtime)
        catalog, key = await asyncio.to_thread(_read, Path(network_file), Path(demand_file), runtime, lib, binary)
        cached = key in _validated
        if not cached:
            try:
                await run_process([str(binary), '-n', str(catalog.network_file), '-r', str(catalog.demand_file),
                                   '--route-steps', '0', '--begin', '0', '--end', '0', '--no-step-log', 'true'])
            except RuntimeError as exc:
                logger.warning('[车流校验] SUMO 加载失败，原因 {}。', exc)
                raise ValueError('路网与车流不匹配，SUMO 无法完整加载，请检查路线、车型和车辆参数。') from exc
        await asyncio.to_thread(catalog.check_sources)
        if not cached:
            _validated.append(key)
    except ValueError as exc:
        logger.warning('[车流校验] 未通过，原因 {}', exc)
        raise
    logger.info('[车流校验] {}，共 {} 条车辆记录。', '相同文件摘要已通过校验' if cached else '逐车路径与 SUMO 加载通过',
                len(catalog.vehicles))
    return catalog
