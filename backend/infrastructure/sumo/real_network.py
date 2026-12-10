"""固定 HTTPS 服务下载 OSM，再通过受控 netconvert 生成真实路网。"""
from __future__ import annotations

import asyncio
import json
import math
import re
import tempfile
import logging
from uuid import uuid4
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from backend.skill_runtime.models import RealNetworkParameters, SkillResult
from backend.infrastructure.artifacts import STAMP_FORMAT, now_shanghai, write_manifest

from .environment import find_netconvert
from .process_runner import run_process

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
MAX_OSM_BYTES = 32 * 1024 * 1024
MAX_NET_BYTES = 128 * 1024 * 1024
ATTRIBUTION = "© OpenStreetMap contributors"
LICENSE_URL = "https://www.openstreetmap.org/copyright"
logger = logging.getLogger(__name__)


async def _request(client: httpx.AsyncClient, method: str, url: str, limit: int, **kwargs: Any) -> bytes:
    async with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        length = response.headers.get("content-length", "")
        if length.isdigit() and int(length) > limit:
            raise RuntimeError(f"远端响应超过大小限制 {limit // 1024} KiB")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > limit:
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
    root = _xml_root(data, "OSM")
    if root.tag != "osm" or root.find("remark") is not None:
        raise ValueError("Overpass 没有返回有效 OSM，可能超时或服务限流")
    if root.find("node") is None or root.find("way") is None:
        raise ValueError("所选区域没有可用道路 node/way，请调整区域")
    if not any(way.find("nd") is not None and any(
        tag.get("k") == "highway" for tag in way.findall("tag")) for way in root.findall("way")):
        raise ValueError("所选区域缺少 highway 道路数据")


async def _download_osm(client: httpx.AsyncClient, box: list[float]) -> tuple[bytes, str]:
    west, south, east, north = box
    query = f'[out:xml][timeout:35][maxsize:33554432];way["highway"]({south:.8f},{west:.8f},{north:.8f},{east:.8f});(._;>;);out body;'
    failures = []
    for endpoint in OVERPASS_ENDPOINTS:
        for attempt in range(3):
            try:
                data = await _request(client, "POST", endpoint, MAX_OSM_BYTES, data={"data": query})
                _validate_osm(data)
                return data, endpoint
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                failures.append(f"{endpoint}: {exc}")
                logger.warning('Overpass attempt failed: endpoint=%s attempt=%s error_type=%s',
                               endpoint, attempt + 1, type(exc).__name__)
                if attempt < 2:
                    # Capacity errors need time to clear. Keep requests bounded;
                    # SkillRuntime also enforces the overall execution deadline.
                    await asyncio.sleep(2 ** (attempt + 1))
    raise RuntimeError("下载 OSM 失败（固定备用服务均已尝试）：" + "；".join(failures))


def _network_statistics(path: Path, vehicle_classes: list[str]) -> dict[str, int]:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("netconvert 没有生成网络文件")
    if path.stat().st_size > MAX_NET_BYTES:
        raise RuntimeError("生成的 NET XML 超过 128 MiB 限制")
    root = _xml_root(path.read_bytes(), "NET")
    if root.tag != "net":
        raise RuntimeError("netconvert 生成的 XML 根节点不是 net")
    junctions = {node.get("id") for node in root.findall("junction")
                 if node.get("type") != "internal" and not node.get("id", "").startswith(":")}

    def usable(lane: ET.Element) -> bool:
        allowed = set(lane.get("allow", "").split())
        disallowed = set(lane.get("disallow", "").split())
        permits = any((not allowed or "all" in allowed or kind in allowed)
                      and "all" not in disallowed and kind not in disallowed for kind in vehicle_classes)
        try:
            speed, length = float(lane.get("speed", "0")), float(lane.get("length", "0"))
            return permits and math.isfinite(speed) and math.isfinite(length) and speed > 0 and length > 0
        except ValueError:
            return False

    edges = [edge for edge in root.findall("edge") if edge.get("function") != "internal"
             and not edge.get("id", "").startswith(":") and any(usable(lane) for lane in edge.findall("lane"))]
    if not junctions or not edges or not any(
        edge.get("from") in junctions and edge.get("to") in junctions for edge in edges
    ):
        raise RuntimeError("生成路网缺少所选交通类别可行驶的非 internal edge 或有效 junction")
    return {"nodes": len(junctions), "edges": len(edges),
            "tls_count": len({logic.get("id") for logic in root.findall("tlLogic")})}


async def _generate_real_network(
    parameters: RealNetworkParameters, output_dir: Path, netconvert_binary: str,
    sumo_home: str, http_timeout_seconds: int, user_agent: str, skill_version: str,
    progress: Callable[[str], Awaitable[None]] | None = None,
    reservation_token: str = '',
) -> SkillResult:
    parameters.validate_complete()
    binary = find_netconvert(netconvert_binary, sumo_home)
    destination = output_dir.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError(f"输出目录必须为空，禁止覆盖已有产物：{destination}")
    marker = destination / ".skill-reserved"
    try:
        with marker.open("x", encoding="utf-8") as stream:
            stream.write(reservation_token)
    except FileExistsError as exc:
        raise ValueError("输出目录已被其他技能执行占用，请分配新目录") from exc
    if any(path != marker for path in destination.iterdir()):
        raise ValueError("输出目录在执行前已被其他任务占用，请分配新目录")
    name = 'real_network'
    stamp = (destination.name[7:] if re.fullmatch(r'output_\d{8}_\d{6}_\d{6}', destination.name)
             else now_shanghai().strftime(STAMP_FORMAT))
    osm_path = destination / f"{name}_{stamp}.osm.xml"
    net_path = destination / f"{name}_{stamp}.net.xml"
    metadata_path = destination / 'manifest.json'
    current = {'status': 'RUNNING', 'parameters': parameters.model_dump(mode='json'),
               'created_at': datetime.now(timezone.utc).isoformat(), 'run_stamp': stamp}
    write_manifest(destination, current)

    async def notify(message: str) -> None:
        current['progress'] = message
        write_manifest(destination, current)
        if progress is not None:
            await progress(message)

    version_output = await run_process([str(binary), "--version"])
    sumo_version = version_output.strip().splitlines()[0] if version_output.strip() else "unknown"
    geocoding = None
    headers = {"User-Agent": user_agent, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    async with httpx.AsyncClient(timeout=http_timeout_seconds, headers=headers, follow_redirects=False) as client:
        if parameters.area_mode == "place_radius":
            await notify("正在解析地点并检查歧义")
            lon, lat, geocoding = await _geocode(client, parameters.location)
            box = parameters.resolved_bbox(lon, lat)
        else:
            box = parameters.resolved_bbox()
        await notify("正在从 OpenStreetMap 下载道路数据")
        osm_data, endpoint = await _download_osm(client, box)
    with osm_path.open("xb") as stream:
        stream.write(osm_data)
    classes = list(parameters.vehicle_classes)
    if parameters.include_pedestrians and "pedestrian" not in classes:
        classes.append("pedestrian")
    command = [str(binary), "--osm-files", str(osm_path), "--output-file", str(net_path),
               "--keep-edges.by-vclass", ",".join(classes), "--tls.default-type", parameters.tls_type,
               "--no-turnarounds"]
    if parameters.include_pedestrians:
        command.append("--sidewalks.guess")
    await notify("正在调用 netconvert 转换真实路网")
    # 为本次执行独占保留文件名，netconvert 只能写入本次创建的占位文件。
    with net_path.open("xb"):
        pass
    # Keep the public output flat: conversion diagnostics live in the manifest.
    with tempfile.TemporaryDirectory(prefix='sumo-netconvert-') as temporary:
        conversion_log = await run_process(command, Path(temporary) / 'netconvert.log')
    current['conversion_log'] = conversion_log
    await notify("正在校验可行驶路网并保存元数据")
    statistics = _network_statistics(net_path, parameters.vehicle_classes)
    # SUMO embeds CLI absolute paths in header comments. Publish only semantic NET XML.
    tree = ET.parse(net_path)
    tree.write(net_path, encoding='utf-8', xml_declaration=True)
    metadata = {
        "skill": "real-network-generation-skill", "skill_version": skill_version, "validated": True,
        "status": "SUCCESS", "run_stamp": stamp, "timezone": "Asia/Shanghai",
        "conversion_log": conversion_log,
        "artifacts": {"osm": osm_path.name, "network": net_path.name},
        "created_at": datetime.now(timezone.utc).isoformat(),
        "parameters": parameters.model_dump(mode="json"), "bbox": box, **statistics,
        "sumo_version": sumo_version, "netconvert_binary": str(binary),
        "netconvert_command": command, "overpass_endpoint": endpoint, "geocoding": geocoding,
        "osm_attribution": ATTRIBUTION, "osm_license": "ODbL 1.0", "osm_copyright_url": LICENSE_URL,
    }
    write_manifest(destination, metadata)
    marker.unlink()
    return SkillResult(artifacts={"osm": osm_path, "network": net_path, "metadata": metadata_path,
                                  "log": metadata_path}, metadata=metadata)


async def generate_real_network(
    parameters: RealNetworkParameters, output_dir: Path, netconvert_binary: str,
    sumo_home: str, http_timeout_seconds: int, user_agent: str, skill_version: str,
    progress: Callable[[str], Awaitable[None]] | None = None,
) -> SkillResult:
    token = uuid4().hex
    try:
        return await _generate_real_network(parameters, output_dir, netconvert_binary, sumo_home,
            http_timeout_seconds, user_agent, skill_version, progress, reservation_token=token)
    except (Exception, asyncio.CancelledError) as exc:
        # Only finalize a directory exclusively reserved by this invocation.
        # Never alter an occupied directory rejected before our reservation.
        try:
            directory = Path(output_dir).resolve()
            marker = directory / '.skill-reserved'
            if marker.is_file() and not marker.is_symlink() and marker.read_text(encoding='utf-8') == token:
                path = directory / 'manifest.json'
                if path.is_symlink():
                    raise ValueError('Manifest must not be a symbolic link')
                manifest = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
                manifest.update(status='CANCELED' if isinstance(exc, asyncio.CancelledError) else 'FAILED',
                                error=f'{type(exc).__name__}: {exc}',
                                finished_at=datetime.now(timezone.utc).isoformat())
                write_manifest(directory, manifest)
        except (OSError, ValueError, TypeError):
            logger.exception('Unable to finalize the failed skill manifest')
        raise
