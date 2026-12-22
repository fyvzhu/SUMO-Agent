"""Read-only SUMO XML catalog for trusted, server-resolved network artifacts.

No subprocess, geocoder, output directory, or installed sumolib is needed. OSM
names are joined only through explicit source identifiers in NET metadata.
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from xml.parsers import expat

from backend.infrastructure.logging import logger


NAME_KEYS = ('name:zh', 'name', 'official_name', 'alt_name', 'short_name',
             'loc_name', 'old_name', 'int_name', 'name:en')
ORIGIN_KEYS = {'origId', 'origID', 'osm:way:id', 'osm_way_id', 'osmid'}


def _read_xml(path: Path, expected_tag: str) -> tuple[ET.Element, str]:
    data = Path(path).read_bytes()

    def reject_declaration(*_args):
        raise ValueError('DTD and entity declarations are not permitted')

    # Expat sees declarations before expanding entities, including UTF-16 input.
    # A byte-pattern check alone would miss non-ASCII XML encodings.
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = reject_declaration
    parser.EntityDeclHandler = reject_declaration
    parser.ExternalEntityRefHandler = reject_declaration
    try:
        parser.Parse(data, True)
        root = ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError) as exc:
        raise ValueError('Invalid network/OSM XML') from exc
    if root.tag != expected_tag:
        raise ValueError(f'Expected <{expected_tag}> XML')
    return root, hashlib.sha256(data).hexdigest()


def _normal(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _name_key(key: str) -> bool:
    return key in NAME_KEYS or key.startswith('name:')


def _parameters(element: ET.Element) -> dict:
    return {p.get('key', ''): p.get('value', '') for p in element.findall('param')}


def _number(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _shape(value: str | None) -> list[list[float]]:
    points = []
    for pair in (value or '').split():
        coordinates = pair.split(',')
        if len(coordinates) not in (2, 3):
            return []
        xy = [_number(coordinates[0]), _number(coordinates[1])]
        if any(x is None for x in xy):
            return []
        points.append(xy)
    return points


def _distance(point: tuple[float, float], shape: list[list[float]]) -> float:
    if not shape:
        return math.inf
    px, py = point
    best = math.hypot(px - shape[0][0], py - shape[0][1])
    for (ax, ay), (bx, by) in zip(shape, shape[1:]):
        dx, dy = bx - ax, by - ay
        denominator = dx * dx + dy * dy
        fraction = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denominator)) if denominator else 0
        best = min(best, math.hypot(px - ax - fraction * dx, py - ay - fraction * dy))
    return best


def _page(limit: int, offset: int) -> None:
    if type(limit) is not int or limit <= 0 or type(offset) is not int or offset < 0:
        raise ValueError('limit must be a positive integer and offset a nonnegative integer')


def _ids(values: list[str], index: dict, label: str) -> list[str]:
    if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v for v in values):
        raise ValueError(f'{label} must contain at least one nonempty ID')
    missing = sorted(value for value in set(values) if value not in index)
    if missing:
        raise ValueError(f'Unknown {label}: {", ".join(missing)}')
    return sorted(set(values))


def _index(elements, label: str) -> dict[str, ET.Element]:
    result = {}
    for element in elements:
        identifier = element.get('id')
        if not identifier or identifier in result:
            raise ValueError(f'Missing or duplicate {label} ID')
        result[identifier] = element
    return result


class NetworkCatalog:
    """An in-memory snapshot; querying never writes to its source artifacts.

    ``root``, ``edges``, ``nodes`` and ``lanes`` expose XML elements for trusted
    editor code to inspect/copy. ``edges`` excludes junction-internal edges;
    ``all_edges`` and ``lanes`` include them. Paths are intentionally not exposed
    in query results: authorization and artifact resolution belong to callers.
    """

    def __init__(self, path: Path, osm_path: Path | None = None):
        self.path = Path(path)
        self.osm_path = Path(osm_path) if osm_path else None
        self.root, self.source_sha256 = _read_xml(self.path, 'net')
        self.all_edges = _index(self.root.findall('edge'), 'edge')
        self.edges = {key: value for key, value in self.all_edges.items()
                      if not key.startswith(':') and value.get('function') != 'internal'}
        self.nodes = _index(self.root.findall('junction'), 'junction')
        self.lanes = _index(self.root.findall('edge/lane'), 'lane')
        self._lane_edges = {lane.get('id'): edge.get('id') for edge in self.all_edges.values()
                            for lane in edge.findall('lane')}
        self._connections = self.root.findall('connection')
        self.location = dict(self.root.find('location').attrib) if self.root.find('location') is not None else {}
        self._forward = self._inverse = None
        self._offset = (0.0, 0.0)
        self._geo_reason = 'Network has no supported metric geographic projection'
        self._configure_projection()
        self.osm_sha256 = None
        self._osm_ways = {}
        if osm_path is not None:
            osm_root, self.osm_sha256 = _read_xml(Path(osm_path), 'osm')
            self._osm_ways = {w.get('id'): {t.get('k'): t.get('v', '') for t in w.findall('tag')}
                              for w in osm_root.findall('way')}
        self._name_index: dict[str, set[str]] = defaultdict(set)
        self._names = {}
        self._display_names = {}
        self._incident: dict[str, set[str]] = defaultdict(set)
        for edge_id, edge in self.edges.items():
            evidence = self._name_evidence(edge)
            self._names[edge_id] = evidence
            self._display_names[edge_id] = self._display_name(evidence)
            for entry in evidence:
                self._name_index[_normal(entry['name'])].add(edge_id)
            for key in ('from', 'to'):
                if edge.get(key):
                    self._incident[edge.get(key)].add(edge_id)
        logger.debug('Network catalog loaded edges={} junctions={} geographic={}',
                     len(self.edges), len(self.nodes), self._forward is not None)

    def _configure_projection(self):
        projection = self.location.get('projParameter', '')
        if not projection or projection in {'!', '-', '.'}:
            return
        try:
            from pyproj import CRS, Transformer
            crs = CRS.from_user_input(projection)
            # Radius is expressed in meters. Do not silently apply it to degrees
            # or feet, nor infer a CRS from the original-coordinate boundary.
            if not crs.is_projected or not crs.axis_info or any(
                    abs(axis.unit_conversion_factor - 1.0) > 1e-9 for axis in crs.axis_info[:2]):
                return
            offset = self.location.get('netOffset', '').split(',')
            if len(offset) != 2 or any(_number(x) is None for x in offset):
                return
            self._offset = tuple(float(x) for x in offset)
            self._forward = Transformer.from_crs('EPSG:4326', crs, always_xy=True)
            self._inverse = Transformer.from_crs(crs, 'EPSG:4326', always_xy=True)
            self._geo_reason = None
        except ImportError:
            self._geo_reason = 'Geographic queries require the optional pyproj projection engine'
        except Exception:
            # Bad external projection metadata disables geography, never names/IDs.
            self._geo_reason = 'Network geographic projection metadata is invalid or unsupported'

    @staticmethod
    def _display_name(evidence: list[dict]) -> str | None:
        # Prefer a declared NET name; only fill an unnamed edge from source OSM.
        # Within each source prefer an explicit Chinese name over generic names.
        for source in ('net', 'osm'):
            for key in NAME_KEYS:
                for entry in evidence:
                    if entry['source'] == source and entry['key'] == key:
                        return entry['name']
        return evidence[0]['name'] if evidence else None

    def _name_evidence(self, edge: ET.Element) -> list[dict]:
        evidence = []

        def add(tags, source, **extra):
            for key, value in tags.items():
                if _name_key(key):
                    for name in value.split(';'):
                        if name.strip():
                            evidence.append({'name': name.strip(), 'key': key, 'source': source, **extra})

        containers = [edge, *edge.findall('lane')]
        for container in containers:
            add(container.attrib, 'net', object_id=container.get('id'))
            add(_parameters(container), 'net', object_id=container.get('id'))
        way_evidence = defaultdict(list)
        for container in containers:
            for tags in (container.attrib, _parameters(container)):
                for key, value in tags.items():
                    if key not in ORIGIN_KEYS:
                        continue
                    # Only explicit provenance fields are tokenized. In
                    # particular an edge called '42#0' is never joined by ID.
                    for token in re.split(r'[;,\s]+', value.strip()):
                        if re.fullmatch(r'-?\d+(?:#\d+)?', token):
                            way_id = token.lstrip('-').split('#', 1)[0]
                            way_evidence[way_id].append({'object_id': container.get('id'),
                                                         'key': key, 'value': value})
        for way_id, lineage in sorted(way_evidence.items()):
            add(self._osm_ways.get(way_id, {}), 'osm', way_id=way_id, lineage=lineage)
        return evidence

    def _geometry(self, edge: ET.Element) -> list[list[float]]:
        geometry = _shape(edge.get('shape'))
        if geometry:
            return geometry
        for lane in edge.findall('lane'):
            geometry = _shape(lane.get('shape'))
            if geometry:
                return geometry
        return []

    def _geographic(self, shape: list[list[float]]) -> list[list[float]] | None:
        if self._inverse is None:
            return None
        result = []
        for x, y in shape:
            try:
                lon, lat = self._inverse.transform(x - self._offset[0], y - self._offset[1], errcheck=True)
            except Exception:
                return None
            if not math.isfinite(lon) or not math.isfinite(lat):
                return None
            result.append([lon, lat])
        return result

    def _lane_record(self, lane_id: str) -> dict:
        lane = self.lanes[lane_id]
        speed = _number(lane.get('speed'))
        shape = _shape(lane.get('shape'))
        return {'lane_id': lane_id, 'edge_id': self._lane_edges[lane_id],
                'index': int(lane.get('index', '0')), 'speed_mps': speed,
                'speed_kmh': speed * 3.6 if speed is not None else None,
                'length_m': _number(lane.get('length')), 'width_m': _number(lane.get('width')),
                'allow': lane.get('allow', '').split(), 'disallow': lane.get('disallow', '').split(),
                'geometry_xy': shape, 'geometry_lonlat': self._geographic(shape),
                'parameters': _parameters(lane), 'attributes': dict(lane.attrib)}

    def _edge_record(self, edge_id: str, details: bool = False) -> dict:
        edge = self.edges[edge_id]
        lanes = edge.findall('lane')
        speeds = [_number(l.get('speed')) for l in lanes]
        lengths = [_number(l.get('length')) for l in lanes]
        speed = max((s for s in speeds if s is not None), default=_number(edge.get('speed')))
        length = max((s for s in lengths if s is not None), default=_number(edge.get('length')))
        shape = self._geometry(edge)
        record = {'edge_id': edge_id, 'name': self._display_names[edge_id],
                  'from': edge.get('from'), 'to': edge.get('to'), 'num_lanes': len(lanes),
                  'speed_kmh': speed * 3.6 if speed is not None else None,
                  'length_m': length, 'geometry_xy': shape, 'geometry_lonlat': self._geographic(shape),
                  'lane_ids': [l.get('id') for l in lanes]}
        if details:
            record.update(aliases=sorted({entry['name'] for entry in self._names[edge_id]}),
                          name_sources=self._names[edge_id],
                          lanes=[self._lane_record(l.get('id')) for l in lanes],
                          parameters=_parameters(edge), attributes=dict(edge.attrib))
        return record

    def summary(self) -> dict:
        return {'source_sha256': self.source_sha256, 'osm_sha256': self.osm_sha256,
                'edge_count': len(self.edges), 'internal_edge_count': len(self.all_edges) - len(self.edges),
                'lane_count': len(self.lanes), 'junction_count': sum(not n.startswith(':') for n in self.nodes),
                'connection_count': len(self._connections), 'tls_count': len(self.root.findall('tlLogic')),
                'named_edge_count': sum(bool(n) for n in self._display_names.values()),
                'unnamed_edge_count': sum(not n for n in self._display_names.values()),
                'road_name_count': len(set(n for n in self._display_names.values() if n)),
                'location': self.location,
                'capabilities': {'projected': any(self._geometry(e) for e in self.edges.values()),
                                 'geographic': self._forward is not None,
                                 'geographic_reason': self._geo_reason},
                'speed_aggregation': 'maximum lane speed', 'length_aggregation': 'maximum lane length'}

    def apply_name_overlay(self, mapping: dict[str, dict | str]) -> None:
        """Apply trusted names after the caller verifies source topology/geometry.

        This in-memory enrichment does not infer lineage or validate its source: the server must
        compare the candidate's edge endpoints and every lane shape first.
        All entries are checked before changing indexes. Reapplying an edge
        replaces that edge's previous overlay while retaining declared NET/OSM
        names. This hook is deliberately absent from the query CLI/API.
        """
        if not isinstance(mapping, dict):
            raise ValueError('Name overlay must be an object')
        if not mapping:
            return
        _ids(list(mapping), self.edges, 'overlay edge IDs')
        prepared = {}
        for edge_id, value in mapping.items():
            if isinstance(value, str):
                value = {'name': value}
            if not isinstance(value, dict) or set(value) - {'name', 'aliases', 'provenance'}:
                raise ValueError('Overlay entries accept name, aliases and provenance only')
            name, aliases, provenance = value.get('name'), value.get('aliases', []), value.get('provenance', {})
            if not isinstance(name, str) or not name.strip():
                raise ValueError('Overlay name must be a nonempty string')
            if not isinstance(aliases, list) or any(not isinstance(a, str) or not a.strip() for a in aliases):
                raise ValueError('Overlay aliases must be a list of nonempty strings')
            if not isinstance(provenance, dict):
                raise ValueError('Overlay provenance must be an object')
            evidence = [{'name': name.strip(), 'source': 'verified_overlay', 'key': 'name',
                         'provenance': dict(provenance)}]
            evidence.extend({'name': alias.strip(), 'source': 'verified_overlay', 'key': 'alt_name',
                             'provenance': dict(provenance)} for alias in aliases)
            prepared[edge_id] = name.strip(), evidence
        for edge_id, (name, evidence) in prepared.items():
            self._names[edge_id] = [entry for entry in self._names[edge_id]
                                    if entry['source'] != 'verified_overlay'] + evidence
            self._display_names[edge_id] = name
        self._name_index.clear()
        for edge_id, evidence in self._names.items():
            for entry in evidence:
                self._name_index[_normal(entry['name'])].add(edge_id)

    def exact_search_name(self, text, proposed):
        """Recover one verbatim search operand only if the catalog recognizes it."""
        operands = re.findall(
            r'(?:查找|搜索|检索|查询)\s*[“「"\x60]?([^，,。！？、\n”」"\x60]+)(?=[，,。！？\n”」"\x60]|$)', text)
        exact = {word.strip() for word in operands if _normal(word) in self._name_index}
        if len(exact) != 1:
            return None
        name, = exact
        if proposed and _normal(proposed) not in _normal(name):
            return None
        return name

    def _resolve_name(self, road_name: str) -> tuple[set[str], bool]:
        if not isinstance(road_name, str) or not road_name.strip():
            raise ValueError('road_name must be a nonempty string')
        query = _normal(road_name)
        if query in self._name_index:
            return set(self._name_index[query]), True
        result = set()
        for name, identifiers in self._name_index.items():
            if query in name or name in query or SequenceMatcher(None, query, name).ratio() >= 0.65:
                result.update(identifiers)
        return result, False

    def _groups(self, identifiers: list[str]) -> list[dict]:
        names = defaultdict(set)
        for edge_id in identifiers:
            names[self._display_names[edge_id] or edge_id].add(edge_id)
        groups = []
        for label, remaining in sorted(names.items()):
            while remaining:
                first = min(remaining)
                component, pending = set(), [first]
                remaining.remove(first)
                while pending:
                    edge_id = pending.pop()
                    component.add(edge_id)
                    edge = self.edges[edge_id]
                    for node in (edge.get('from'), edge.get('to')):
                        adjacent = remaining & self._incident.get(node, set())
                        remaining.difference_update(adjacent)
                        pending.extend(adjacent)
                groups.append({'label': f'{label} ({first})', 'edge_ids': sorted(component)})
        return groups

    def search_roads(self, road_name: str | None = None, edge_ids: list[str] | None = None,
                     center_lon: float | None = None, center_lat: float | None = None,
                     radius_m: float | None = None, limit: int = 20, offset: int = 0) -> dict:
        _page(limit, offset)
        identifiers = set(_ids(edge_ids, self.edges, 'edge IDs')) if edge_ids is not None else set(self.edges)
        exact = True
        if road_name is not None:
            named, exact = self._resolve_name(road_name)
            identifiers.intersection_update(named)
        if any(value is not None for value in (center_lon, center_lat, radius_m)):
            values = (center_lon, center_lat, radius_m)
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
                raise ValueError('Longitude, latitude and positive radius_m must be supplied together as finite numbers')
            if not (-180 <= center_lon <= 180 and -90 <= center_lat <= 90 and radius_m > 0):
                raise ValueError('Invalid longitude, latitude or radius_m')
            if self._forward is None:
                raise ValueError(self._geo_reason)
            try:
                x, y = self._forward.transform(center_lon, center_lat, errcheck=True)
                if not math.isfinite(x) or not math.isfinite(y):
                    raise ValueError('Coordinates cannot be projected')
                point = x + self._offset[0], y + self._offset[1]
            except Exception as exc:
                raise ValueError('Coordinates cannot be projected into this network') from exc
            filtered = set()
            for edge_id in identifiers:
                edge = self.edges[edge_id]
                shapes = [self._geometry(edge), *[_shape(l.get('shape')) for l in edge.findall('lane')]]
                if not any(shapes):
                    raise ValueError(f'Cannot apply radius: edge {edge_id} has no usable geometry')
                if min(_distance(point, shape) for shape in shapes) <= radius_m:
                    filtered.add(edge_id)
            identifiers = filtered
        selected = sorted(identifiers)
        groups = self._groups(selected)
        return {'edge_ids': selected, 'matches': [self._edge_record(e) for e in selected[offset:offset + limit]],
                'total': len(selected), 'exact': exact,
                'ambiguous': bool(selected) and ((road_name is not None and not exact) or
                                               (road_name is not None and edge_ids is None and len(groups) > 1)),
                'groups': groups, 'limit': limit, 'offset': offset}

    def road_details(self, edge_ids: list[str]) -> dict:
        identifiers = _ids(edge_ids, self.edges, 'edge IDs')
        return {'edge_ids': identifiers, 'matches': [self._edge_record(e, True) for e in identifiers],
                'total': len(identifiers)}

    def search_junctions(self, query: str | None = None, road_names: list[str] | None = None,
                         limit: int = 20, offset: int = 0) -> dict:
        _page(limit, offset)
        candidates = {n for n in self.nodes if not n.startswith(':')}
        exact = True
        ambiguous = False
        if road_names is not None:
            if not isinstance(road_names, list) or not road_names:
                raise ValueError('road_names must be a nonempty list')
            for road_name in road_names:
                result = self.search_roads(road_name=road_name)
                exact = exact and result['exact']
                ambiguous = ambiguous or result['ambiguous']
                candidates.intersection_update({node for edge_id in result['edge_ids']
                                                for node in (self.edges[edge_id].get('from'), self.edges[edge_id].get('to'))})
        if query is not None:
            if not isinstance(query, str) or not query.strip():
                raise ValueError('query must be a nonempty string')
            needle = _normal(query)
            exact_nodes, fuzzy_nodes = set(), set()
            for identifier in candidates:
                node = self.nodes[identifier]
                names = [identifier, node.get('name', ''), *[v for k, v in _parameters(node).items() if _name_key(k)]]
                if any(needle == _normal(n) for n in names if n):
                    exact_nodes.add(identifier)
                elif any(needle in _normal(n) for n in names if n):
                    fuzzy_nodes.add(identifier)
            candidates = exact_nodes or fuzzy_nodes
            if not exact_nodes:
                exact = False
                ambiguous = ambiguous or bool(fuzzy_nodes)
        identifiers = sorted(candidates)
        records = []
        for identifier in identifiers[offset:offset + limit]:
            node = self.nodes[identifier]
            records.append({'junction_id': identifier, 'name': node.get('name'), 'type': node.get('type'),
                            'x': _number(node.get('x')), 'y': _number(node.get('y')),
                            'edge_ids': sorted(self._incident.get(identifier, set())),
                            'attributes': dict(node.attrib)})
        return {'junction_ids': identifiers, 'matches': records, 'total': len(identifiers),
                'exact': exact, 'ambiguous': bool(identifiers) and (ambiguous or len(identifiers) > 1),
                'limit': limit, 'offset': offset}

    def lane_details(self, lane_ids: list[str]) -> dict:
        identifiers = _ids(lane_ids, self.lanes, 'lane IDs')
        return {'lane_ids': identifiers, 'matches': [self._lane_record(l) for l in identifiers],
                'total': len(identifiers)}

    def connections(self, junction_id: str | None = None, edge_ids: list[str] | None = None) -> dict:
        if junction_id is not None and junction_id not in self.nodes:
            raise ValueError(f'Unknown junction ID: {junction_id}')
        selected = set(_ids(edge_ids, self.edges, 'edge IDs')) if edge_ids is not None else None
        records = []
        for connection in self._connections:
            source, target = connection.get('from'), connection.get('to')
            # An internal via lane can have its own continuation connection.
            # Count a directed turn once, at the external source lane.
            if source not in self.edges:
                continue
            if selected is not None and not selected.intersection((source, target)):
                continue
            source_edge, target_edge = self.all_edges.get(source), self.all_edges.get(target)
            if junction_id is not None and not (
                    (source_edge is not None and source_edge.get('to') == junction_id) or
                    (target_edge is not None and target_edge.get('from') == junction_id)):
                continue
            records.append(dict(connection.attrib))
        return {'matches': records, 'total': len(records)}

    def compare(self, other_catalog: 'NetworkCatalog') -> dict:
        if not isinstance(other_catalog, NetworkCatalog):
            raise ValueError('Comparison requires another NetworkCatalog')

        def canonical(element):
            return element.tag, tuple(sorted(element.attrib.items())), (element.text or '').strip(), tuple(
                canonical(child) for child in element)

        def difference(before, after):
            return {'added': sorted(after.keys() - before.keys()), 'removed': sorted(before.keys() - after.keys()),
                    'changed': sorted(key for key in before.keys() & after.keys()
                                      if canonical(before[key]) != canonical(after[key]))}

        before_connections = {canonical(c) for c in self._connections}
        after_connections = {canonical(c) for c in other_catalog._connections}
        return {'identical': self.source_sha256 == other_catalog.source_sha256 and self.osm_sha256 == other_catalog.osm_sha256,
                'source_sha256': self.source_sha256, 'other_source_sha256': other_catalog.source_sha256,
                'edges': difference(self.edges, other_catalog.edges),
                'lanes': difference(self.lanes, other_catalog.lanes),
                'junctions': difference(self.nodes, other_catalog.nodes),
                'connections': {'added_count': len(after_connections - before_connections),
                                'removed_count': len(before_connections - after_connections)},
                'location_changed': self.location != other_catalog.location,
                'osm_names_changed': self.osm_sha256 != other_catalog.osm_sha256}
