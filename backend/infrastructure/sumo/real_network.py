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
from .validation import inspect_network, validate_network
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
            logger.warning('OSM HTTP failure endpoint={} status={} content_type={} body={}',
                url, response.status_code, response.headers.get('content-type'),
                bytes(snippet).decode('utf-8', errors='replace').replace('\n', ' ')[:1000])
            response.raise_for_status()
        length = response.headers.get("content-length", "")
        if limit and length.isdigit() and int(length) > limit:
            raise RuntimeError(f"远端响应超过大小限制 {limit // 1024} KiB")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if limit and len(data) > limit:
                raise RuntimeError(f"远端响应超过大小限制 {limit // 1024} KiB")
        return bytes(data)


async def _geocode(client: httpx.AsyncClient, location: str) -> tuple[float, float, dict]:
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
            if attempt == 1:
                raise RuntimeError(f"Nominatim 地理编码失败：{exc}") from exc
            await asyncio.sleep(1)
    if not records:
        raise ValueError(f"未找到地点“{location}”，请补充城市/行政区或改用经纬度")
    if len(records) > 1:
        choices = "；".join(str(item.get("display_name", "未知地点")) for item in records[:5])
        raise ValueError(f"地点“{location}”存在多个候选：{choices}。请补充详细地点或使用经纬度")
    try:
        item = records[0]
        lon, lat = float(item["lon"]), float(item["lat"])
        if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 < lat < 90):
            raise ValueError("坐标越界")
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Nominatim 返回无效中心坐标") from exc
    return lon, lat, {"display_name": item.get("display_name"), "osm_type": item.get("osm_type"), "osm_id": item.get("osm_id")}


async def _geocode_area(client: httpx.AsyncClient, location: str) -> tuple[list[float], dict]:
    raw = await _request(client, "GET", NOMINATIM, 256 * 1024, params={
        "q": location, "format": "jsonv2", "limit": 5, "dedupe": 1,
    })
    try:
        records = json.loads(raw)
        if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
            raise ValueError('响应不是有效地点列表')
    except (ValueError, TypeError) as exc:
        raise RuntimeError('Nominatim 返回无效地点列表') from exc
    if not records:
        raise ValueError(f'未找到地点“{location}”，请补充城市/行政区')
    if len(records) != 1:
        choices = '；'.join(str(item.get('display_name', '未知地点')) for item in records[:5])
        raise ValueError(f'地点“{location}”存在多个候选：{choices}。请补充详细地点')
    item = records[0]
    try:
        south, north, west, east = [float(value) for value in item['boundingbox']]
        box = validate_bbox([west, south, east, north])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'Nominatim 区域边界无效：{exc}') from exc
    logger.info('Resolved place={} bbox={} osm_type={} osm_id={}',
                location, box, item.get('osm_type'), item.get('osm_id'))
    return box, {'display_name': item.get('display_name'), 'osm_type': item.get('osm_type'),
                 'osm_id': item.get('osm_id'), 'extent_source': 'nominatim_boundingbox'}


resolve_place_area = _geocode_area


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
    # Standard OSM map calls accept at most 0.25 square degrees. Be conservative
    # to avoid dense-city node limits; larger extents go straight to Overpass.
    west, south, east, north = box
    return (east - west) * (north - south) <= 0.01


async def _download_osm(client: httpx.AsyncClient, box: list[float],include_background=False,attempts=3) -> tuple[bytes, str]:
    west, south, east, north = box
    read_timeout = client.timeout.read
    query_timeout = 180 if read_timeout is None else max(1, min(180, int(read_timeout) - 5))
    query = f'[out:xml][timeout:{query_timeout}];way["highway"]({south:.8f},{west:.8f},{north:.8f},{east:.8f});(._;>;);out body;'
    if include_background:
        area=f'({south:.8f},{west:.8f},{north:.8f},{east:.8f})'
        selectors=['way["highway"]','way["building"]','way["landuse"]','way["natural"]','way["waterway"]',
            'relation["type"="multipolygon"]["building"]','relation["type"="multipolygon"]["landuse"]',
            'relation["type"="multipolygon"]["natural"]','relation["type"="multipolygon"]["water"]']
        query=f'[out:xml][timeout:{query_timeout}];('+''.join(s+area+';' for s in selectors)+');(._;>>;);out body;'
    failures = []
    providers = ([OSM_MAP_ENDPOINT] if _map_eligible(box) else []) + list(OVERPASS_ENDPOINTS)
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
                logger.info('OSM download attempt={} endpoint={} bbox={}', attempt + 1, endpoint, box)
                if endpoint == OSM_MAP_ENDPOINT:
                    data = await _request(client, 'GET', endpoint, MAX_OSM_BYTES,
                        params={'bbox': ','.join(map(str, box))})
                else:
                    data = await _request(client, "POST", endpoint, MAX_OSM_BYTES, data={"data": query})
                _validate_osm(data)
                logger.info('OSM downloaded endpoint={} bytes={} elapsed={:.2f}s',
                            endpoint, len(data), time.monotonic() - started)
                return data, endpoint
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                last_error=exc
                detail = f'{type(exc).__name__}: {exc}'
                failures.append(f'{endpoint}: {detail}')
                logger.warning('OSM attempt failed endpoint={} attempt={} reason={}', endpoint, attempt + 1, detail)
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


def _network_statistics(path: Path, vehicle_classes: list[str]) -> dict[str, int]:
    return inspect_network(path, vehicle_classes)[0]


async def generate_real_network(
    parameters: RealNetworkParameters, output_dir: Path, netconvert_binary: str,
    sumo_home: str, http_timeout_seconds: int, user_agent: str, skill_version: str,
    progress: Callable[[str], Awaitable[None]] | None = None,
    manifest_name: str = 'manifest.json', allow_existing_output: bool = False,
    total_timeout_seconds: float = 240, source_network: Path | None = None, source_sha256: str | None = None,
    source_osm: Path | None = None,
) -> SkillResult:
    started=time.monotonic()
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
            if parameters.area_mode == 'place_radius':
                await notify('正在解析地点并检查歧义')
                lon, lat, geocoding = await _geocode(client, parameters.location)
                box = parameters.resolved_bbox(lon, lat)
            elif parameters.area_mode == 'place_area':
                await notify('正在解析地点区域边界并检查歧义')
                if parameters.bbox is not None:
                    box = parameters.resolved_bbox()
                    geocoding = {'extent_source': 'confirmed_nominatim_boundingbox', 'location': parameters.location}
                else:
                    box, geocoding = await resolve_place_area(client, parameters.location)
            else:
                box = parameters.resolved_bbox()
            await notify('正在从 OpenStreetMap 下载道路数据')
            stage = 'download'
            cached=Path(source_osm).read_bytes() if source_osm else None
            if cached:
                _validate_osm(cached)
                osm_data,endpoint=cached,'owned_source_osm'
            else:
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
        stage = 'conversion'
        if source_network is not None:
            import hashlib
            data=Path(source_network).read_bytes()
            if not source_sha256 or hashlib.sha256(data).hexdigest()!=source_sha256:
                raise ValueError('补充背景的源路网版本已变化')
            net_path.write_bytes(data)
        with tempfile.TemporaryDirectory(prefix='sumo-netconvert-') as temporary:
            log_path = Path(temporary) / 'netconvert.log'
            try:
                run.content['conversion_log'] = await run_process(command, log_path) if source_network is None else 'Reused immutable validated source network for background enrichment'
            finally:
                if log_path.is_file():
                    run.content['conversion_log'] = log_path.read_text(encoding='utf-8')
                    run.save()
        from .network_names import preserve_osm_names
        if source_network is None:await asyncio.to_thread(preserve_osm_names, net_path, osm_path)
        await notify('正在检查结构、SUMO 加载、连通性和严格路径探测')
        stage = 'validation'
        from .network_processing import condition_network
        processing = await condition_network(net_path, parameters.vehicle_classes, sumo_home,
            netconvert_binary=netconvert_binary, progress=progress,extract_core=source_network is None)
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
