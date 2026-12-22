"""Register immutable local NETs in the same inventory used for generated artifacts."""

import asyncio
import hashlib
import json
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid5, NAMESPACE_URL

from backend.config.config import settings
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.network_query import _read_xml
from backend.infrastructure.sumo.validation import NetworkValidationError, validate_network
from backend.infrastructure.sumo.network_topology import external_edges, permits
from backend.skill_runtime.edit_models import VEHICLE_CLASSES
from backend.persistence.models.network_record import NetworkRecord
from .resources import network_view, owner_key


def inspect_upload(path):
    root, digest = _read_xml(path, 'net')
    for element in root.iter():
        if element.tag.split('}')[-1] == 'include' or any(
            k in element.attrib for k in ('href', 'file', 'output')
        ):
            raise ValueError('请提供不引用外部文件的独立 SUMO 路网。')
    edges = external_edges(root)
    # Upload has no requested class. Prefer passenger, but retain dedicated bus/rail networks.
    kinds = ['passenger', *sorted(VEHICLE_CLASSES - {'passenger', 'ignoring'})]
    kind = next((kind for kind in kinds if any(
        permits(lane, kind) for edge in edges.values() for lane in edge.iterfind('lane')
    )), None)
    if kind is None:
        raise ValueError('上传路网没有可供支持车型通行的道路。')
    return len(edges), kind, digest


async def import_network(manager, owner, session_id, data, name, *, origin=None):
    if PureWindowsPath(name).name != name or ':' in name or not name.lower().endswith('.net.xml') or PureWindowsPath(name).is_reserved():
        raise ValueError('请上传有效的 .net.xml 文件。')
    key = owner_key(owner)
    digest = hashlib.sha256(data).hexdigest()
    identifier = str(uuid5(NAMESPACE_URL, json.dumps([key, session_id, name, digest, str(origin)] if origin else [key, session_id, name, digest])))
    existing = await manager.get_network(owner, identifier, session_id=session_id)
    if existing:
        return existing
    with TemporaryDirectory(prefix='sumo-net-check-') as tmp:
        path = Path(tmp) / 'input.net.xml'
        await asyncio.to_thread(path.write_bytes, data)
        count, kind, checksum = await asyncio.to_thread(inspect_upload, path)
        if checksum != digest:
            raise ValueError('路网文件在校验期间已变更，请重新上传。')
        try:
            validation = await validate_network(path, [kind], settings.sumo_home)
        except NetworkValidationError as exc:
            logger.warning('[路网导入] 上传路网未通过结构或加载校验，原因 {}', exc)
            raise ValueError('SUMO 无法加载该路网，请检查节点、车道和连接。') from exc
        stats = dict(validation['statistics'], edges=count, validation=validation,
                     quality_status=validation['status'])
    async with manager._lock:
        async with manager.session_factory() as session:
            existing = await session.get(NetworkRecord, identifier)
            if existing:
                return network_view(existing)
            directory = manager.upload_store.root / key / identifier
            if directory.resolve() != directory:
                raise ValueError('上传目录不能使用链接。')
            directory.mkdir(parents=True, mode=0o700, exist_ok=False)
            target = directory / name
            try:
                with target.open('xb') as stream:
                    await asyncio.to_thread(stream.write, data)
                row = NetworkRecord(
                    id=identifier,
                    owner_id=key,
                    job_id=identifier,
                    status='SUCCESS',
                    parameters_json=json.dumps(dict(network_type='uploaded', session_id=session_id)),
                    metadata_json=json.dumps(
                        dict(**stats, network_type='uploaded', source_sha256=digest, validated=True, _local_origin=str(origin) if origin else None)
                    ),
                    artifacts_json=json.dumps({'network': name}),
                    output_dir=str(directory),
                )
                session.add(row)
                await session.flush()
                view = network_view(row)
                await session.commit()
            except Exception:
                if target.exists() and not target.is_symlink():
                    target.unlink()
                directory.rmdir()
                raise
    logger.bind(session_id=session_id).info('[路网导入] 本地路网通过加载检查，已登记为会话资源，共 {} 条道路。', stats['edges'])
    return view
