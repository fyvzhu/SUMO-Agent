"""Optional administrative zones from the downloaded OSM and the final SUMO NET."""
import asyncio
import csv
import hashlib
import io
import json
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from backend.infrastructure.logging import logger
from backend.skill_runtime.models import SkillResult
from backend.uploads.parsing import _inside
from .background import LayerOutput
from .network_topology import reachable, reverse_graph, strong_components
from .traffic_common import load_sumo_lib


def rings(parts, nodes):
    """Assemble unordered and reversed member ways, reject missing or branching joins."""
    work = [list(p) for p in parts]
    result = []
    while work:
        chain = work.pop()
        while chain[-1] != chain[0]:
            following = [i for i, p in enumerate(work) if chain[-1] in (p[0],p[-1])]
            if len(following) != 1:
                raise ValueError('open or ambiguous ring')
            part = work.pop(following[0])
            if part[0] != chain[-1]:
                part.reverse()
            chain.extend(part[1:])
        if len(set(chain)) < 3 or len(set(chain)) != len(chain) - 1:
            raise ValueError('degenerate ring')
        result.append([nodes[k] for k in chain])
    return result


def polygons(outer, inner, nodes):
    shells = [[r] for r in rings(outer,nodes)]
    if not shells:
        raise ValueError('no outer ring')
    for hole in rings(inner,nodes):
        candidates = [shell for shell in shells if _inside(hole[0], shell[0])]
        if len(candidates) != 1:
            raise ValueError('unassigned hole')
        candidates[0].append(hole)
    return shells


def boundaries(path):
    """Read already validated OSM. Incomplete relations are common at map boundaries."""
    nodes, ways, relations = {}, {}, []
    parser = ET.iterparse(path, events=('start', 'end'))
    _, root = next(parser)
    for event, e in parser:
        if event != 'end':
            continue
        if e.tag == 'node':
            nodes[e.get('id')] = (float(e.get('lon')),float(e.get('lat')))
        elif e.tag == 'way':
            ways[e.get('id')] = [nd.get('ref') for nd in e.findall('nd')]
        elif e.tag == 'relation':
            tags = {t.get('k'):t.get('v') for t in e.findall('tag')}
            if (tags.get('boundary') == 'administrative' and e.get('id', '').isdigit()
                    and tags.get('admin_level', '').isdigit()):
                members = [(m.get('ref'),m.get('role', '')) for m in e.findall('member')
                           if m.get('type') == 'way' and m.get('role', '') in ('','outer','inner')]
                relations.append((e.get('id'), tags, members))
        else:
            continue
        root.clear()
    groups = defaultdict(list)
    skipped = Counter()
    for key, tags, members in relations:
        try:
            level = int(tags.get('admin_level','0'))
            geo = polygons([ways[w] for w,r in members if r != 'inner'],
                           [ways[w] for w,r in members if r == 'inner'],nodes)
        except KeyError:
            skipped['missing_member'] += 1
            continue
        except (ValueError, IndexError):
            skipped['invalid_ring'] += 1
            continue
        groups[level].append(dict(zone_id='osm_' + key, name=tags.get('name') or key, level=level, geo=geo))
    return dict(groups), len(relations), dict(skipped)


def contains(x, y, ring):
    import numpy as np
    points = np.array(ring, dtype=float)
    lo, hi = points.min(axis=0), points.max(axis=0)
    idx = np.flatnonzero((x>=lo[0]) & (x<=hi[0]) & (y>=lo[1]) & (y<=hi[1]))
    result = np.zeros(len(x),dtype=bool)
    if not len(idx):
        return result
    # Sort by latitude so each segment tests only the crossing scanlines.
    idx = idx[np.argsort(y[idx])]
    yy = y[idx]
    first, last = points[1:, 1], points[:-1, 1]
    start, stop = np.searchsorted(yy, [np.minimum(first, last), np.maximum(first, last)])
    for i in np.flatnonzero(start < stop):
        target = idx[start[i]:stop[i]]
        a, b = ring[i]
        c, d = ring[i+1]
        result[target] ^= x[target] < a + (c-a)*(y[target]-b)/(d-b)
    return result


def _mask(x, y, polygons):
    import numpy as np
    inside = np.zeros(len(x), dtype=bool)
    for shell, *holes in polygons:
        mask = contains(x, y, shell)
        for hole in holes:
            mask &= ~contains(x, y, hole)
        inside |= mask
    return inside


def road_roles(net, vehicle):
    """Each source reaches the same core from which every sink can be reached."""
    edges = {e.getID(): e for e in net.getEdges()
             if not e.getID().startswith(':') and e.allows(vehicle)}
    if not edges:
        raise ValueError('路网没有允许该车型通行的道路')
    graph = {key: {out.getID() for out in edge.getAllowedOutgoing(vehicle) if out.getID() in edges}
             for key, edge in edges.items()}
    reverse = reverse_graph(graph)
    _, rank = strong_components(graph, reverse)
    largest = Counter(rank.values()).most_common(1)[0][0]
    core = {key for key, component in rank.items() if component == largest}
    return edges, reachable(reverse, core), reachable(graph, core)


def assign(groups, net, parent_id=None, vehicle='passenger'):
    import numpy as np
    from sumolib.geomhelper import polyLength, positionAtShapeOffset

    edges, sources, sinks = road_roles(net, vehicle)
    ids = np.asarray(list(edges))
    points = [positionAtShapeOffset(e.getShape(), polyLength(e.getShape()) / 2) for e in edges.values()]
    x, y = map(np.atleast_1d, net.convertXY2LonLat(*np.asarray(points).T))
    parent = next((z for rows in groups.values() for z in rows if z['zone_id'] == parent_id), None)
    scope = _mask(x, y, parent['geo']) if parent else np.ones(len(ids), dtype=bool)
    best, selected = (0, 0), []
    for level, zones in groups.items():
        if parent and level <= parent['level']:
            continue
        # Keep sparse indices, never a dense zones x roads matrix. Skip ambiguous overlaps.
        hits = np.zeros(len(ids), dtype=int)
        matches = []
        for zone in zones:
            indices = np.flatnonzero(scope & _mask(x, y, zone['geo']))
            hits[indices] += 1
            matches.append(indices)
        usable, mapped = [], 0
        for zone, indices in zip(zones, matches):
            roads = set(ids[indices[hits[indices] == 1]].tolist())
            src, dst = roads & sources, roads & sinks
            if src and dst:
                usable.append(dict(zone, sources=sorted(src), sinks=sorted(dst)))
                mapped += len(src | dst)
        # One administrative level only. Break coverage ties in favour of finer boundaries.
        if len(usable) >= 2 and (mapped, level) > best:
            best, selected = (mapped, level), usable
    return sorted(selected, key=lambda z: z['zone_id']), dict(
        scope_edges=int(scope.sum()), mapped_edges=best[0], admin_level=best[1],
        zone_count=len(selected), vehicle_class=vehicle)


def zone_xml(zones):
    root = ET.Element('tazs')
    for z in zones:
        item = ET.SubElement(root, 'taz', id=z['zone_id'])
        for tag, role in [('tazSource', 'sources'), ('tazSink', 'sinks')]:
            for edge in z[role]:
                ET.SubElement(item, tag, id=edge, weight='1')
    return root


def export(zones):
    import shapefile
    from pyproj import CRS

    table = io.StringIO(newline='')
    rows = csv.writer(table)
    rows.writerow(['zone_id', 'name', 'admin_level', 'source_count', 'sink_count'])
    files = {ext: io.BytesIO() for ext in ('shp', 'shx', 'dbf')}
    features = []
    with shapefile.Writer(**files, shapeType=shapefile.POLYGON) as shape:
        shape.field('zone_id', 'C', size=40)
        shape.field('name', 'C', size=128)
        shape.field('osm_admin', 'N', size=4)
        for zone in zones:
            key, name, level = zone['zone_id'], zone['name'], zone['level']
            # OSM labels are untrusted when opened in spreadsheet software.
            label = "'" + name if name.lstrip().startswith(('=', '+', '-', '@')) else name
            rows.writerow([key, label, level, len(zone['sources']), len(zone['sinks'])])
            polygons, parts = [], []
            for polygon in zone['geo']:
                oriented = []
                for i, ring in enumerate(polygon):
                    area = sum(a*d - b*c for (a,b), (c,d) in zip(ring, ring[1:]))
                    # GeoJSON exterior CCW, Shapefile exterior CW. Holes are reversed.
                    forward = ring if (area > 0) == (i == 0) else ring[::-1]
                    oriented.append(forward)
                    parts.append(forward[::-1])
                polygons.append(oriented)
            shape.poly(parts)
            shape.record(key, name.encode('utf8')[:128].decode('utf8', 'ignore'), level)
            features.append(dict(type='Feature', properties=dict(zone_id=key, name=name, osm_admin=level),
                                 geometry=dict(type='MultiPolygon', coordinates=polygons)))
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, 'w', zipfile.ZIP_DEFLATED) as archive:
        for ext, stream in files.items():
            archive.writestr('zones.' + ext, stream.getvalue())
        archive.writestr('zones.prj', CRS.from_epsg(4326).to_wkt(version='WKT1_ESRI'))
        archive.writestr('zones.cpg', 'UTF-8')
    geo = json.dumps(dict(type='FeatureCollection', features=features), ensure_ascii=False)
    return {'taz': ('.taz.xml', ET.tostring(zone_xml(zones), encoding='utf-8', xml_declaration=True)),
            'zones_geojson': ('.geojson', geo.encode()),
            'zones_shp': ('.zip', zipped.getvalue()),
            'zone_ids': ('.csv', table.getvalue().encode('utf-8-sig'))}


def build(osm, net_path, geocoding, runtime):
    groups, total, skipped = boundaries(osm)
    report = dict(status='unavailable', relations=total, skipped=skipped)
    if not any(len(rows) >= 2 for rows in groups.values()):
        return {}, dict(report, reason='缺少至少两个同级的完整行政区边界')
    parent = 'osm_' + str(geocoding.get('osm_id')) if geocoding.get('osm_type') == 'relation' else None
    net = load_sumo_lib(runtime).net.readNet(str(net_path), withFoes=False)
    zones, stats = assign(groups, net, parent)
    report.update(stats)
    if not zones:
        return {}, dict(report, reason='同一层级内具有可达起终点的分区不足两个')
    outputs = export(zones)
    return outputs, dict(report, status='ready', taz_sha256=hashlib.sha256(outputs['taz'][1]).hexdigest())


async def prepare_zones(result, runtime):
    """Only a completed real-network download may publish derived files."""
    paths = {}
    try:
        net = Path(result.artifacts['network'])
        logger.info('[交通分区] 正在从本次下载的 OSM 提取完整行政区边界，按最终路网筛选起终点。')
        async with asyncio.timeout(runtime.background_timeout_seconds):
            outputs, report = await asyncio.to_thread(
                build, result.artifacts['osm'], net, result.metadata.get('geocoding') or {}, runtime)
        if outputs:
            layer = LayerOutput(net.parent, result.metadata['run_stamp'])
            for kind, (suffix, data) in outputs.items():
                paths[kind] = layer.reserve(suffix, 'zones')
                paths[kind].write_bytes(data)
            logger.info('[交通分区] 行政层级 {}，生成 {} 个可用分区，覆盖范围内道路 {}/{} 条。',
                        report['admin_level'], report['zone_count'], report['mapped_edges'], report['scope_edges'])
        else:
            logger.info('[交通分区] {}，保留路网，生成分区车流时可自行提供分区。', report['reason'])
    except Exception as exc:
        for path in paths.values():
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning('[交通分区] 清理本次未完成的分区文件失败，类型 {}。', path.suffix)
        paths.clear()
        report = dict(status='failed', error_type=type(exc).__name__, reason=str(exc) or type(exc).__name__)
        logger.warning('[交通分区] 自动生成失败，已保留合格路网和背景结果。原因 {}', report['reason'])
    files = {**result.metadata.get('artifacts', {}), **{k: v.name for k, v in paths.items()}}
    return SkillResult({**result.artifacts, **paths}, dict(result.metadata, admin_zones=report, artifacts=files))
