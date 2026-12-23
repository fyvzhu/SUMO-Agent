"""Read-only early feedback, before a user confirms a demand job."""
import asyncio
import json
from pathlib import Path

from backend.domain.validation import InputError
from .traffic_io import interval, is_xml, number, require, table, turn_rows, xml


class MissingInput(InputError):
    def __init__(self, role, message, code='reference_mismatch', *, category='E10'):
        if category:
            super().__init__(category, code, [role], message, evidence={'role':role, 'detail':message[:240]})
        else:
            ValueError.__init__(self, message)
        self.role = role


def _zone_ids(path):
    if is_xml(path):
        return {z.get('id') for z in xml(path).findall('taz')}
    from backend.uploads.parsing import _zone_id, parse_upload
    data = Path(path).read_bytes()
    if data.startswith(b'PK'):
        return set(parse_upload(data, '.zip')['zone_ids'])
    content = json.loads(data.decode('utf-8-sig'))
    if not isinstance(content, dict):
        raise ValueError('需要 GeoJSON 分区对象')
    features = content.get('features', []) if content.get('type') == 'FeatureCollection' else [content]
    if not isinstance(features, list) or not all(isinstance(f, dict) for f in features):
        raise ValueError('分区要素格式错误')
    return {_zone_id(f) for f in features}


def _rows(role, path, request):
    if role == 'turns':
        rows = turn_rows(path)
    elif is_xml(path):
        if role == 'detectors':
            return [{'detector_id': d.get('id')} for d in xml(path).iter('detectorDefinition')]
        if role == 'od_matrix':
            return [{'origin_zone': r.get('from'), 'destination_zone': r.get('to')}
                    for r in xml(path).iter('tazRelation')]
        return []
    else:
        rows = table(path)
    fields = {
        'od_data': (['origin_lon','origin_lat','destination_lon','destination_lat']
                    if 'origin_lon' in rows[0] else ['O_lon','O_lat','D_lon','D_lat']),
        'od_matrix': ['origin_zone','destination_zone','vehicle_count'],
        'inflows': ['source_edge'], 'turns': ['from_edge','to_edge','probability'],
        'gps': ['vehicle_id','timestamp','lon','lat'], 'detectors': ['detector_id','lane_id','pos_m'],
        'counts': (['Detector','Time','qPKW','qLKW','vPKW','vLKW'] if request.engine == 'dfrouter'
                   else ['detector_id' if 'detector_id' in rows[0] else 'edge_id', 'count']),
    }
    for line, row in enumerate(rows, 2):
        try:
            require(row, fields[role])
            if 'begin' in row or 'end' in row:
                interval(row, request)
            if 'count' in row:
                number(row['count'], '计数', integer=True)
        except ValueError as exc:
            raise ValueError(f'{role} 第{line}行：{exc}') from exc
    return rows


def _check_turns(data, catalog):
    # An inflow may reach the measured turn downstream. Only require actual network connections.
    if not catalog.edges:
        return
    pairs = {(r['from_edge'], r['to_edge']) for r in data['turns']}
    sources = {r['source_edge'] for r in data['inflows']}
    names = {}
    unresolved = (sources | {ref for pair in pairs for ref in pair}) - catalog.edges.keys()
    if unresolved:
        for key, edge in catalog.edges.items():
            if edge.get('name') in unresolved:
                names.setdefault(edge.get('name'), set()).add(key)

    def resolve(ref, role):
        if ref in catalog.edges:
            return {ref}
        if ref in names:
            return names[ref]
        raise MissingInput(role, f'当前路网中找不到道路 {ref}，请核对 Edge ID。')

    for source in sorted(sources):
        resolve(source, 'inflows')
    # Keep only requested connections in memory. SUMO resolves ambiguous names by vehicle class.
    pending = set()
    for a, b in sorted(pairs):
        starts, ends = resolve(a, 'turns'), resolve(b, 'turns')
        if len(starts) == len(ends) == 1:
            pending.add((next(iter(starts)), next(iter(ends))))
    for link in catalog.root.iter('connection'):
        pending.discard((link.get('from'), link.get('to')))
        if not pending:
            return
    if pending:
        a, b = min(pending)
        raise MissingInput('turns', f'当前路网没有从 {a} 到 {b} 的直接转向连接，请核对转向比例文件。')


def check_files(request, files, catalog):
    data = {}
    for role, path in files.items():
        if role == 'route_pool':
            continue
        try:
            data[role] = _zone_ids(path) if role == 'zones' else _rows(role, path, request)
        except ValueError as exc:
            raise MissingInput(role, str(exc), 'invalid_content', category='E09') from exc

    if request.method == 'detector':
        counts = data['counts']
        key = 'Detector' if request.engine == 'dfrouter' else 'detector_id'
        if counts and key in counts[0]:
            if 'detectors' not in data:
                raise MissingInput('detectors', '按 detector_id 计数还需要上传检测器位置映射文件', category=None)
            missing = {r[key] for r in counts} - {r['detector_id'] for r in data['detectors']}
            if missing:
                raise MissingInput('detectors', '位置映射文件缺少流量表中的检测器编号：' + '、'.join(sorted(missing)[:5]))
    elif request.method == 'taz_od':
        used = {r[key] for r in data['od_matrix'] for key in ('origin_zone', 'destination_zone')}
        missing = used - data['zones']
        if not used or None in used or missing:
            label = '自动分区' if request.admin_zones else '所选分区'
            examples = '、'.join(sorted(filter(None, missing))[:5])
            detail = f'未找到编号：{examples}。' if examples else ''
            raise MissingInput('od_matrix', f'OD 矩阵的分区编号与{label}不匹配。{detail}请修正矩阵，或提供对应的自定义分区。')
    elif request.method == 'turn_ratio':
        _check_turns(data, catalog)


async def preflight(request, files, catalog):
    if request.edge_csv:
        from .edge_od import read_edge_od, batch_summary
        try:
            records = await asyncio.to_thread(read_edge_od, files['edge_od'], request, catalog.edges.__contains__)
        except InputError:
            raise
        except ValueError as exc:
            raise MissingInput('edge_od', str(exc), 'invalid_edge_od', category='E09') from exc
        return batch_summary(records)
    if request.method=='od_pair':
        for field, reference in [('origin', request.origin), *[('via_edge_ids', eid) for eid in request.via_edge_ids],
                                 ('destination', request.destination)]:
            if reference in catalog.edges:continue
            selection=catalog.search_roads(reference)
            if len(selection['edge_ids']) != 1:
                raise InputError('E10','edge_not_unique',[field],
                                 '起点、终点或途经道路未唯一定位，请提供具体方向的 Edge ID：'+reference,
                                 action='clarify_user')
    needs_geography=request.method in {'geo_od','gps'} or (request.method=='taz_od' and 'zones' in files and not is_xml(files['zones']))
    if needs_geography and request.crs=='EPSG:4326' and catalog._inverse is None:
        raise ValueError('该路网没有地理投影；真实经纬度不能直接用于未配准网格。可明确使用 local_xy 或选择真实路网。')
    await asyncio.to_thread(check_files, request, files, catalog)
