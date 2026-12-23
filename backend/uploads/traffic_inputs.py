"""Immutable role-tagged input assets, isolated by owner and conversation."""

import hashlib, json, os, re, shutil, uuid
from datetime import datetime, timezone
from backend.domain.validation import InputError
from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.sumo.traffic_io import _xml_root, inspect_input
from backend.infrastructure.logging import logger
from .parsing import upload_limit
from .analysis import candidates as csv_roles, csv_view, temporal_extent


def inspect_demand(data, name):
    """Accept self-contained SUMO demand. Pair validation also checks network semantics."""
    if not name.lower().endswith('.rou.xml') or not data or len(data) > upload_limit(name):
        raise ValueError('请提供有效的 .rou.xml 车流文件。')
    root = _xml_root(data, '车流')
    if root.tag != 'routes':
        raise ValueError('车流文件必须以 <routes> 为根节点。')
    for item in root.iter():
        if item.tag == 'include' or '}' in item.tag or any(
            key.split('}')[-1] in {'file', 'files', 'href', 'output'} for key in item.attrib
        ):
            raise ValueError('车流 XML 不允许引用外部文件。')
    records = sum(item.tag in {'vehicle', 'flow', 'trip', 'person', 'personFlow'} for item in root)
    if not records and any(item.tag not in {'vType', 'vTypeDistribution'} for item in root):
        raise ValueError('请提供包含车辆或车流的 .rou.xml 文件，不能仅提供候选路线池。')
    return {'format': 'xml', 'records': records}


class TrafficInputs:
    def create_input(self, owner_id, session_id, task_id, role, data, filename, *, origin=None, proposed=None):
        if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session_id):
            raise ValueError('车流输入需要有效会话')
        name = self._name(filename)
        body, mapping = data, {}
        if name.lower().endswith('.csv'):
            body, mapping, columns = csv_view(data, proposed=proposed)
        summary = inspect_demand(data, name) if role == 'source_demand' else inspect_input(body, name, role)
        if summary['format'] == 'csv':
            summary.update(temporal_extent(body, summary['columns']))
        if mapping:
            summary.update(mapping=mapping, execution_sha256=hashlib.sha256(body).hexdigest())
            logger.info('[字段映射] 已核对 {} 列，保留原始文件。', len(mapping))
        owner = self._owner(owner_id)
        id_ = uuid.uuid4().hex
        descriptor = {
            'id': id_,
            'name': name,
            'filename': name,
            'type': 'demand_input',
            'created_at': datetime.utcnow().isoformat() + 'Z',
            'role': role,
            'session_id': session_id,
            **summary,
        }
        metadata = {
            'owner': owner,
            'task_id': task_id,
            'session_id': session_id,
            'descriptor': descriptor,
            'sha256': hashlib.sha256(data).hexdigest(),
        }
        descriptor['sha256'] = metadata['sha256']
        if role == 'source_demand':
            if origin:
                metadata['_local_origin'] = str(origin)
        directory = self.root / owner
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError('不安全的文件目录')
        stage = directory / ('.tmp-' + uuid.uuid4().hex)
        stage.mkdir(mode=0o700)
        try:
            self._write(stage / 'original', data)
            if mapping:
                self._write(stage / 'mapped.csv', body)
            self._write(
                stage / 'metadata.json',
                json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode('utf-8'),
            )
            os.replace(stage, directory / id_)
        except BaseException:
            shutil.rmtree(stage)
            raise
        logger.debug(
            'Traffic input stored session={} role={} records={} sha256={}',
            session_id,
            role,
            summary['records'],
            metadata['sha256'],
        )
        return descriptor

    def get_input(self, owner_id, id_, session_id, *, verify_origin=False):
        owner = self._owner(owner_id)
        if not isinstance(id_, str) or not re.fullmatch(r'[a-f0-9]{32}', id_):
            raise ValueError('无效输入资源编号')
        directory = self.root / owner / id_
        try:
            for path in (directory.parent, directory, directory / 'metadata.json', directory / 'original'):
                if path.is_symlink() or path.resolve() != path:
                    raise ValueError('不安全的输入路径')
            if (directory / 'metadata.json').stat().st_size > 65536:
                raise ValueError('存储文件大小异常')
            metadata = json.loads((directory / 'metadata.json').read_text(encoding='utf-8'))
            descriptor = metadata['descriptor']
            if (
                metadata.get('owner') != owner
                or metadata.get('session_id') != session_id
                or descriptor.get('session_id') != session_id
                or descriptor.get('type') != 'demand_input'
                or descriptor.get('id') != id_
            ):
                raise ValueError('输入不属于当前用户或会话')
            if (directory / 'original').stat().st_size > upload_limit(descriptor['name']):
                raise ValueError('存储文件大小异常')
            digest = file_sha256(directory / 'original')
            if digest != metadata['sha256'] or descriptor.get('sha256', digest) != digest:
                raise ValueError('输入完整性检查失败')
            if verify_origin and (origin := metadata.get('_local_origin')):
                from backend.service.path_inputs import checked_input

                _, data = checked_input(origin)
                if hashlib.sha256(data).hexdigest() != metadata['sha256']:
                    raise ValueError('原车流已变更，请重新提供车流文件。')
            if not descriptor.get('created_at'):
                stamp = (directory / 'original').stat().st_mtime
                descriptor['created_at'] = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
            return descriptor
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError('输入资源不可用') from exc

    def input_path(self, owner_id, id_, session_id, *, verify_origin=False):
        self.get_input(owner_id, id_, session_id, verify_origin=verify_origin)
        return self.root / self._owner(owner_id) / id_ / 'original'

    def execution_path(self, owner_id, id_, session_id):
        descriptor = self.get_input(owner_id, id_, session_id)
        directory = self.root / self._owner(owner_id) / id_
        if not descriptor.get('mapping'):
            return directory / 'original'
        path = directory / 'mapped.csv'
        if (path.is_symlink() or not path.is_file() or path.resolve() != path
                or file_sha256(path) != descriptor['execution_sha256']):
            raise ValueError('映射数据已变化，请重新提供原文件。')
        return path

    def list_inputs(self, owner_id, session_id):
        return self._list_owned(owner_id, session_id, self.get_input)

    def _list_owned(self, owner_id, session_id, read):
        directory = self.root / self._owner(owner_id)
        if not session_id or not directory.is_dir() or directory.resolve() != directory:
            return []
        result = []
        for child in directory.iterdir():
            if not re.fullmatch(r'[a-f0-9]{32}', child.name):
                continue
            try:
                result.append(read(owner_id, child.name, session_id))
            except ValueError:
                continue
        return result


def partition_inputs(parts, allowed, *, proposals=None):
    """Keep unambiguous files, without arbitrarily picking one of two duplicates."""
    accepted, duplicates, errors = {}, set(), []
    for part in parts:
        try:
            role, = identify_roles([part], allowed, proposals=proposals)
        except ValueError as exc:
            if isinstance(exc, InputError):
                errors.append(exc)
            else:
                errors.append(InputError('E09', 'invalid_content', sorted(allowed),
                                         f'{part[1]}（{exc}）'))
            continue
        if role in accepted:
            duplicates.add(role)
            errors.append(InputError('E08', 'duplicate_role', [role],
                                     f'{part[1]} 与 {accepted[role][1]} 用途重复，请只提供一份'))
        else:
            accepted[role] = part
    for role in duplicates:
        del accepted[role]
    return accepted, errors


XML_ROLES = {
    'stops': {'busStop'},
    'zones': {'taz'},
    'od_matrix': {'tazRelation'},
    'turns': {'edgeRelation', 'toEdge'},
    'detectors': {'detectorDefinition'},
    'route_pool': {'route', 'routeDistribution'},
}


def identify_roles(parts, allowed, *, proposals=None):
    """Identify an unordered group by its content. Never guess ambiguous roles."""
    roles = []
    for body, title in parts:
        validated = body
        if not body.strip():
            raise ValueError('文件内容为空。')
        if body.lstrip(b'\xef\xbb\xbf \t\r\n').startswith(b'<'):
            tags = {e.tag for e in _xml_root(body, '输入文件').iter()}
            candidates = [k for k, v in XML_ROLES.items() if tags & v]
        elif title.lower().endswith(('.geojson', '.json', '.zip')):
            candidates = ['zones']
        else:
            proposed = (proposals or {}).get(hashlib.sha256(body).hexdigest())
            validated, _, columns = csv_view(body, proposed=proposed)
            candidates = csv_roles(columns)
        eligible = set(candidates).intersection(allowed)
        if len(eligible) != 1:
            if candidates:
                raise InputError('E08', 'ambiguous_role', sorted(eligible or allowed),
                                 f'文件 {title} 的内容与所需角色不匹配或用途不明确，请核对文件后分别上传。',
                                 evidence={'detected_roles':sorted(candidates)}, action='inspect_resource')
            raise InputError('E09', 'missing_columns_or_tags', sorted(allowed),
                             f'文件 {title} 缺少识别所需用途的列或标签，请核对文件内容。')
        role = eligible.pop()
        if role in roles:
            raise ValueError('同一角色只能提供一份文件，请检查重复文件。')
        inspect_input(validated, title, role)
        roles.append(role)
    return roles
