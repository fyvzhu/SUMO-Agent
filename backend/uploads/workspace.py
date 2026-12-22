"""Unassigned, immutable message attachments. A domain import is a separate step."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4

from backend.infrastructure.logging import logger
from backend.uploads.analysis import candidates, csv_view, region_profile
from backend.uploads.parsing import upload_limit
from backend.uploads.traffic_inputs import _xml_root, XML_ROLES

MAX_BATCH = 64 * 1024 * 1024


def describe(data, name):
    suffix = Path(name).suffix.lower()
    info = {'format': suffix.lstrip('.')}
    if suffix == '.csv':
        body, _, fields = csv_view(data)
        roles = candidates(fields)
        if 'od_data' in roles:
            roles.append('od_extent')
        text = body.decode('utf-8-sig')
        header = text.partition('\n')[0]
        rows = csv.reader(io.StringIO(text), delimiter=';' if header.count(';') > header.count(',') else ',')
        next(rows)
        # Row values may contain private locations or identifiers. Only expose the schema.
        count = sum(1 for row in rows if row)
        info.update(columns=fields[:64], rows=count)
    elif suffix in {'.geojson', '.json', '.zip'}:
        area = region_profile(data, suffix)
        roles = list(area['available_modes'])
        if 'taz_extent' in roles:
            roles.append('zones')
        info.update({k: area[k] for k in ('bbox','crs','feature_count') if k in area})
    elif suffix == '.xml':
        root = _xml_root(data, '附件')
        info['root'] = root.tag
        if name.lower().endswith('.net.xml') and root.tag == 'net':
            roles = ['source_network', 'comparison_network']
        elif name.lower().endswith('.rou.xml') and root.tag == 'routes':
            roles = ['source_demand', 'route_pool']
        else:
            tags = {node.tag for node in root.iter()}
            roles = [k for k, names in XML_ROLES.items() if tags & names]
    else:
        raise ValueError('不支持的附件格式')
    return {**info, 'candidate_roles': roles}


def folder(store, owner, sid):
    if not sid:
        raise ValueError('附件缺少会话')
    directory = store.root / store._owner(owner) / 'attachments' / hashlib.sha256(sid.encode()).hexdigest()
    if directory.resolve() != directory:
        raise ValueError('附件目录不可用')
    return directory


def stage(store, owner, sid, data, filename):
    name = store._name(filename)
    if not data or len(data) > upload_limit(name):
        raise ValueError('附件为空或超出大小限制')
    try:
        profile = describe(data, name)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError('CSV 编码或格式有误') from exc
    directory = folder(store, owner, sid)
    directory.mkdir(parents=True, exist_ok=True)
    rid = uuid4().hex
    record = dict(type='file', resource_id=rid, name=name, size=len(data), version=rid,
                  sha256=hashlib.sha256(data).hexdigest(), profile=profile)
    tmp = Path(tempfile.mkdtemp(dir=directory))
    try:
        store._write(tmp / 'original', data)
        store._write(tmp / 'metadata.json', json.dumps(record, ensure_ascii=False).encode())
        os.replace(tmp, directory / rid)
    except BaseException:
        shutil.rmtree(tmp)
        raise
    logger.bind(session_id=sid).info('[附件暂存] id={} format={} bytes={}', rid, profile['format'], len(data))
    return {k: record[k] for k in ('type','resource_id','name','size')}


def load(store, owner, sid, rid, *, with_bytes=False):
    if not re.fullmatch('[0-9a-f]{32}', rid):
        raise ValueError('附件编号无效')
    root = folder(store, owner, sid) / rid
    meta, original = root / 'metadata.json', root / 'original'
    try:
        if meta.resolve() != meta or original.resolve() != original or meta.stat().st_size > 256 * 1024:
            raise ValueError('附件记录无效')
        record = json.loads(meta.read_bytes())
        if record['resource_id'] != rid or original.stat().st_size != record['size']:
            raise ValueError('附件版本已改变')
        if with_bytes:
            if record['size'] > upload_limit(record['name']):
                raise ValueError('附件过大')
            data = original.read_bytes()
            if hashlib.sha256(data).hexdigest() != record['sha256']:
                raise ValueError('附件内容已改变')
            return record, data
        return record
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError('附件不存在或不属于当前会话') from exc
