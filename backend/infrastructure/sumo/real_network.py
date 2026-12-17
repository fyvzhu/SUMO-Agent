"""固定 HTTPS 服务下载 OSM，再通过受控 netconvert 生成真实路网。"""
from __future__ import annotations

import asyncio
import json
import math
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from backend.skill_runtime.models import RealNetworkParameters, SkillResult, validate_bbox
from backend.skill_runtime.output import OutputRun

from .environment import find_netconvert
from .process_runner import run_process
from .errors import NetworkStageError
from backend.infrastructure.logging import logger

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
OSM_MAP_ENDPOINT = 'https://api.openstreetmap.org/api/0.6/map'
# No application download-size/area cap. Explicit HTTP/time/cancellation budgets
# still apply; public servers may enforce their own resource quotas.
MAX_OSM_BYTES = 0
ATTRIBUTION = "© OpenStreetMap contributors"
LICENSE_URL = "https://www.openstreetmap.org/copyright"


async def _request(client: httpx.AsyncClient, method: str, url: str, limit: int, **kwargs: Any) -> bytes:
    async with client.stream(method, url, **kwargs) as response:
        if response.is_error:
            snippet = bytearray()
            async for chunk in response.aiter_bytes():
                snippet.extend(chunk[:2048 - len(snippet)])
                if len(snippet) >= 2048:
                    break
            logger.debug('OSM HTTP failure endpoint={} status={} content_type={} body={}',
                url, response.status_code, response.headers.get('content-type'),
                bytes(snippet).decode('utf-8', errors='replace').replace('\n', ' ')[:1000])
            detail=bytes(snippet).decode('utf-8',errors='replace').strip()
            raise httpx.HTTPStatusError(f'HTTP {response.status_code}: {detail}',request=response.request,response=response)
        length = response.headers.get("content-length", "")
        if limit and length.isdigit() and int(length) > limit:
            raise RuntimeError(f"远端响应超过大小限制 {limit // 1024} KiB")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if limit and len(data) > limit:
                raise RuntimeError(f"远端响应超过大小限制 {limit // 1024} KiB")
        return bytes(data)


async def _resolve_place(client: httpx.AsyncClient, location: str) -> dict:
    for attempt in range(2):
        try:
            raw = await _request(client, "GET", NOMINATIM, 256 * 1024, params={
                "q": location, "format": "jsonv2", "limit": 5, "dedupe": 1,
            })
            records = json.loads(raw)
            if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                raise ValueError("响应不是有效地点列表")
            break
        except (httpx.HTTPError, ValueError) as exc:
            transient = isinstance(exc, httpx.TransportError)
            if isinstance(exc,httpx.HTTPStatusError):
                reason = f'HTTP {exc.response.status_code}'
                transient = exc.response.status_code in (502,503,504)
            elif isinstance(exc,httpx.TimeoutException):
                reason = '请求超时'
            elif isinstance(exc,httpx.TransportError):
                reason = '连接中断或无法连接服务'
            else:
                reason = '返回无效地点列表'
            logger.warning('地名解析失败 服务=Nominatim 次数={} 类型={} 原因={}',
                           attempt+1, type(exc).__name__, reason)
            if attempt or not transient:
                raise RuntimeError(f'Nominatim 地名解析失败，{reason}（{type(exc).__name__}）') from exc
            await asyncio.sleep(1)
    if not records:
        raise ValueError(f"未找到地点“{location}”，请补充城市/行政区或改用经纬度")
    if len(records) > 1:
        choices = "；".join(str(item.get("display_name", "未知地点")) for item in records[:5])
        raise ValueError(f"地点“{location}”存在多个候选：{choices}。请补充详细地点或使用经纬度")
    return records[0]


async def resolve_place_center(client: httpx.AsyncClient, location: str) -> tuple[float, float, dict]:
    item = await _resolve_place(client, location)
    try:
        lon, lat = float(item["lon"]), float(item["lat"])
        if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 < lat < 90):
            raise ValueError("坐标越界")
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Nominatim 返回无效中心坐标") from exc
    return lon, lat, {"display_name": item.get("display_name"), "osm_type": item.get("osm_type"), "osm_id": item.get("osm_id")}


async def resolve_place_area(client: httpx.AsyncClient, location: str) -> tuple[list[float], dict]:
    item = await _resolve_place(client, location)
    try:
        south, north, west, east = [float(value) for value in item['boundingbox']]
        box = validate_bbox([west, south, east, north])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'Nominatim 区域边界无效：{exc}') from exc
    feature_box=list(box)
    surroundings={}
    # A landmark's footprint (e.g. Tiananmen gate) is not a road network.
    # Preserve administrative/locality extents; disclose landmark surroundings
    # in the confirmation before this expanded rectangle is submitted.
    category=item.get('category',item.get('class'))
    if category and category not in {'boundary','place'}:
        mid_lat=(south+north)/2
        dy=math.degrees(.8/6371.0088);dx=dy/math.cos(math.radians(mid_lat))
        box=validate_bbox([west-dx,south-dy,east+dx,north+dy])
        surroundings={'feature_bbox':feature_box,'surroundings_m':800}
    logger.info('[地名解析] 已匹配 {}，覆盖边界 {}，地图对象 {} {}',
                location, box, item.get('osm_type'), item.get('osm_id'))
    return box, {'display_name': item.get('display_name'), 'osm_type': item.get('osm_type'),
                 'osm_id': item.get('osm_id'), 'extent_source': 'landmark_surroundings' if surroundings else 'nominatim_boundingbox',**surroundings}


def _xml_root(data: bytes, kind: str) -> ET.Element:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{kind} XML 必须使用 UTF-8 编码") from exc
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError(f"{kind} XML 不允许包含 DTD 或实体声明")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"{kind} XML 无效：{exc}") from exc


def _validate_osm(data: bytes) -> None:
    # Overpass sometimes returns HTTP 200 XHTML for a database/runtime error.
    # Detect it before the XML security guard; never enable DTD processing.
    snippet = data[:8192].decode('utf-8', errors='replace')
    if re.search(r'<(?:\w+:)?html\b|<!DOCTYPE\s+html', snippet, re.IGNORECASE):
        detail = re.sub(r'<[^>]*>', ' ', snippet)
        detail = ' '.join(detail.split())
        marker = detail.lower().find('error')
        detail = detail[max(0, marker):][:700]
        raise ValueError(f'下载服务返回 HTML 错误页面：{detail}')
    root = _xml_root(data, "OSM")
    if root.tag != "osm":
        raise ValueError('下载服务没有返回有效 OSM 数据')
    if root.find('remark') is not None:
        raise ValueError('Overpass 查询未完成：' + ''.join(root.find('remark').itertext())[:700])
    if root.find("node") is None or root.find("way") is None:
        raise ValueError("所选区域没有可用道路 node/way，请调整区域")
    if not any(way.find("nd") is not None and any(
        tag.get("k") == "highway" for tag in way.findall("tag")) for way in root.findall("way")):
        raise ValueError("所选区域缺少 highway 道路数据")


def _map_eligible(box):
    # This selects a provider, not a restriction on accepted user extents.
    # Start with Overpass for city-scale extents; the map endpoint can still
    # serve them in complete, merged tiles if Overpass is unavailable.
    west, south, east, north = box
    return (east-west)*(north-south)<=.25


async def _download_osm(client: httpx.AsyncClient, box: list[float],include_background=True,attempts=3) -> tuple[bytes, str]:
    west, south, east, north = box
    read_timeout = client.timeout.read
    query_timeout = 180 if read_timeout is None else max(1, min(180, int(read_timeout) - 5))
    area=f'({south:.8f},{west:.8f},{north:.8f},{east:.8f})'
    query = f'[out:xml][timeout:{query_timeout}];(way["highway"]{area};relation["type"="restriction"]{area};);(._;>;);out body;'
    admin_query = None
    if include_background:
        area=f'({south:.8f},{west:.8f},{north:.8f},{east:.8f})'
        selectors=['way["highway"]','relation["type"="restriction"]','way["building"]','way["landuse"]','way["natural"]','way["waterway"]','way["leisure"]',
            'relation["type"="multipolygon"]["building"]','relation["type"="multipolygon"]["landuse"]',
            'relation["type"="multipolygon"]["natural"]','relation["type"="multipolygon"]["water"]']
        # Include local administrative boundaries, but never recurse into all
        # subareas of a city or fetch unrelated roads outside the requested bbox.
        admin = f'rel["boundary"="administrative"]["admin_level"~"^([6-9]|10|11)$"]{area}->.admin;'
        header = f'[out:xml][timeout:{query_timeout}];'
        base = '(' + ''.join(s + area + ';' for s in selectors) + ');(._;>>;)'
        query = header + base + ';out body;'
        admin_query = (header + admin + base + '->.map;way(r.admin)[!"highway"]->.borders;'
                       '(.map;.admin;.borders;node(w.borders););out body;')
    failures = []
    providers = ([OSM_MAP_ENDPOINT]+list(OVERPASS_ENDPOINTS) if _map_eligible(box)
                 else list(OVERPASS_ENDPOINTS)+[OSM_MAP_ENDPOINT])
    disabled = set()
    started = time.monotonic()
    # Try the alternatives before repeatedly waiting on an unavailable server.
    # Back off between rounds, not between independent providers.
    last_error=None
    for attempt in range(attempts):
        retry_after = 0.0
        for endpoint in providers:
            if endpoint in disabled:
                continue
            try:
                logger.info('[路网下载] 第 {} 次请求 OSM 道路及背景数据，服务 {}。', attempt + 1, endpoint)
                logger.debug('下载范围 bbox={}', box)
                if endpoint == OSM_MAP_ENDPOINT:
                    from .osm_map import download_map
                    data = await download_map(client,box,_request,_xml_root,endpoint)
                else:
                    data = await _request(client, "POST", endpoint, MAX_OSM_BYTES, data={"data": admin_query or query})
                _validate_osm(data)
                logger.info('[数据下载] {} 已返回有效地图数据，共 {} 字节，耗时 {:.2f} 秒。',
                            endpoint, len(data), time.monotonic() - started)
                return data, endpoint
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                # If an enriched Overpass request failed, preserve the original
                # road/background query on subsequent attempts without adding requests.
                if endpoint != OSM_MAP_ENDPOINT:
                    admin_query = None
                last_error=exc
                detail = f'{type(exc).__name__}: {exc}'
                failures.append(f'{endpoint}: {detail}')
                logger.warning('[下载失败] {} 第 {} 次请求未成功，原因 {}', endpoint, attempt + 1, detail)
                if isinstance(exc, httpx.HTTPStatusError):
                    code = exc.response.status_code
                    if 400 <= code < 500 and code not in {408,425,429}:
                        disabled.add(endpoint)
                    if code == 429:
                        try:
                            retry_after = max(retry_after, float(exc.response.headers.get('retry-after', '2')))
                        except ValueError:
                            retry_after = max(retry_after, 2)
                if 'open64' in str(exc) and 'Unix_Socket' in str(exc):
                    disabled.add(endpoint)  # An absent database cannot recover in two seconds.
        if len(disabled) == len(providers):
            break
        if attempt < attempts-1:
            await asyncio.sleep(max(2 ** (attempt + 1), retry_after))
    raise NetworkStageError('download', '下载 OSM 失败（可用下载服务均已尝试）：' + '；'.join(failures)) from last_error


async def generate_real_network(
    parameters: RealNetworkParameters, output_dir: Path, netconvert_binary: str,
    sumo_home: str, http_timeout_seconds: int, user_agent: str, skill_version: str,
    progress: Callable[[str], Awaitable[None]] | None = None,
    manifest_name: str = 'manifest.json', allow_existing_output: bool = False,
) -> SkillResult:
    parameters.validate_complete()
    binary = find_netconvert(netconvert_binary, sumo_home)
    run = OutputRun(output_dir, manifest_name, allow_existing_output)
    run.content['parameters'] = parameters.model_dump(mode='json')
    run.save()
    stage = 'preparing'
    try:
        async def notify(message):
            run.content['progress'] = message
            run.save()
            if progress is not None:
                await progress(message)

        version_output = await run_process([str(binary), '--version'])
        sumo_version = version_output.strip().splitlines()[0] if version_output.strip() else 'unknown'
        geocoding = None
        headers = {'User-Agent': user_agent, 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'}
        async with httpx.AsyncClient(timeout=http_timeout_seconds, headers=headers, follow_redirects=False) as client:
            if parameters.area_mode == 'place_area':
                await notify('正在解析地点区域边界并检查歧义')
                if parameters.bbox is not None:
                    box = parameters.resolved_bbox()
                    geocoding = {'extent_source': 'confirmed_place_extent', 'location': parameters.location}
                else:
                    box, geocoding = await resolve_place_area(client, parameters.location)
            else:
                box = parameters.resolved_bbox()
            await notify('正在从 OpenStreetMap 下载道路数据')
            stage = 'download'
            osm_data, endpoint = await _download_osm(client, box)
        osm_path = run.reserve('.osm.xml', 'real_network')
        osm_path.write_bytes(osm_data)
        net_path = run.reserve('.net.xml', 'real_network')
        classes = list(parameters.vehicle_classes)
        if parameters.include_pedestrians and 'pedestrian' not in classes:
            classes.append('pedestrian')
        command = [str(binary), '--osm-files', str(osm_path), '--output-file', str(net_path),
                   '--keep-edges.by-vclass', ','.join(classes), '--tls.default-type', parameters.tls_type,
                   '--no-turnarounds', '--output.street-names', 'true', '--output.original-names', 'true']
        if parameters.include_pedestrians:
            command.append('--sidewalks.guess')
        await notify('正在调用 netconvert 转换真实路网')
        logger.info('[路网转换] 正在调用 netconvert 转换 OSM 道路，构建路口和车道连接。')
        stage = 'conversion'
        with tempfile.TemporaryDirectory(prefix='sumo-netconvert-') as temporary:
            log_path = Path(temporary) / 'netconvert.log'
            try:
                run.content['conversion_log'] = await run_process(command, log_path)
            finally:
                if log_path.is_file():
                    run.content['conversion_log'] = log_path.read_text(encoding='utf-8')
                    run.save()
        from .network_names import preserve_osm_names
        await asyncio.to_thread(preserve_osm_names, net_path, osm_path)
        logger.info('[路网转换] netconvert 已生成路网并完成道路名称处理，开始检查连通性。')
        await notify('正在检查结构、SUMO 加载、连通性和严格路径探测')
        stage = 'validation'
        from .network_processing import condition_network
        processing = await condition_network(net_path, parameters.vehicle_classes, sumo_home,
            netconvert_binary=netconvert_binary, progress=progress,extract_core=True)
        report = processing['validation']
        # SUMO embeds local command paths in comments; remove comments before publication.
        ET.parse(net_path).write(net_path, encoding='utf-8', xml_declaration=True)
        metadata = {
            **run.content, 'skill': 'real-network-generation-skill', 'skill_version': skill_version,
            'validated': True, 'validation': report, 'processing': processing, 'quality_status': report['status'], 'validation_status': report['status'],
            'status': 'SUCCESS', 'timezone': 'Asia/Shanghai',
            'artifacts': {'osm': osm_path.name, 'network': net_path.name},
            'background':{'status':'pending'},
            'finished_at': datetime.now(timezone.utc).isoformat(),
            'bbox': box, **report['statistics'], 'sumo_version': sumo_version,
            'netconvert_binary': str(binary), 'netconvert_command': command,
            'download_endpoint': endpoint,
            'download_source': 'osm_map' if endpoint == OSM_MAP_ENDPOINT else 'overpass',
            'overpass_endpoint': endpoint if endpoint in OVERPASS_ENDPOINTS else None, 'geocoding': geocoding,
            'extent_semantics': 'bounding_rectangle',
            'osm_attribution': ATTRIBUTION, 'osm_license': 'ODbL 1.0', 'osm_copyright_url': LICENSE_URL,
        }
        run.finish(metadata)
        return SkillResult({'osm': osm_path, 'network': net_path, 'metadata': run.manifest_path,
                            'log': run.manifest_path}, metadata)
    except (Exception, asyncio.CancelledError) as exc:
        run.fail(exc)
        if isinstance(exc, Exception) and not isinstance(exc, NetworkStageError):
            raise NetworkStageError(stage, str(exc)) from exc
        raise
