"""Bounded upload parsers. Inputs resolve to a rectangle, not exact clipping.

OD CSV uses O_lon,O_lat,D_lon,D_lat headers (case insensitive; UTF-8 BOM is
accepted). Coordinates are WGS84 and every origin/destination is checked. A
100-metre buffer on all sides makes even a singleton OD extent usable.
GeoJSON defaults to WGS84; declared CRS and Shapefile .prj use pyproj.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import stat
import zipfile
from pathlib import PurePosixPath
from typing import Any

from backend.skill_runtime.models import validate_bbox

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ZIP_FILES = 32
MAX_FEATURES = 10_000
MAX_COORDINATES = 100_000
MAX_CSV_ROWS = 50_000
# Bound worst-case quadratic ring/boundary checks as well as input size.
MAX_GEOMETRY_COMPARISONS = 500_000


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Coordinates must be finite numbers")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Coordinates must be finite numbers")
    return result


def _bbox(points: list[tuple[float, float]]) -> list[float]:
    if not points:
        raise ValueError("No usable coordinates")
    return [min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points)]


def merge_boxes(boxes: list[list[float]]) -> list[float]:
    if not boxes:
        raise ValueError("No usable geometry")
    return validate_bbox([min(b[0] for b in boxes), min(b[1] for b in boxes),
                          max(b[2] for b in boxes), max(b[3] for b in boxes)])


def _zone_id(feature: dict) -> str | None:
    props = feature.get("properties") or {}
    if not isinstance(props, dict):
        raise ValueError("Feature properties must be an object")
    normalized = {str(key).lower(): value for key, value in props.items()}
    candidates = [normalized.get(key) for key in ("zone_id", "taz_id", "taz", "zone", "id")]
    candidates.append(feature.get("id"))
    for candidate in candidates:
        if candidate is None:
            continue
        if isinstance(candidate, bool) or not isinstance(candidate, (str, int)):
            raise ValueError("Zone IDs must be strings or integers")
        value = str(candidate).strip()
        if not value or len(value) > 128 or any(ord(char) < 32 for char in value):
            raise ValueError("Zone ID is empty or too long")
        return value
    return None


def _transformer(crs: Any):
    from pyproj import CRS, Transformer
    if isinstance(crs, dict):
        if crs.get("type") != "name" or not isinstance(crs.get("properties"), dict):
            raise ValueError("Unsupported GeoJSON CRS declaration")
        crs = crs["properties"].get("name")
    if not isinstance(crs, str) or not crs.strip() or len(crs) > 16_384:
        raise ValueError("Invalid CRS declaration")
    try:
        source = CRS.from_user_input(crs)
        if not (source.is_geographic or source.is_projected):
            raise ValueError("CRS must be geographic or projected")
        return Transformer.from_crs(source, CRS.from_epsg(4326), always_xy=True)
    except Exception as exc:
        raise ValueError("Unsupported or invalid CRS") from exc


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a, b, point):
    return (_cross(a, b, point) == 0 and min(a[0], b[0]) <= point[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= point[1] <= max(a[1], b[1]))


def _intersects(a, b, c, d):
    if (max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0])
            or max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1])):
        return False
    x, y, z, w = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    return ((x * y < 0 and z * w < 0) or _on_segment(a, b, c) or _on_segment(a, b, d)
            or _on_segment(c, d, a) or _on_segment(c, d, b))


def _inside(point, ring):
    inside = False
    x, y = point
    for a, b in zip(ring, ring[1:]):
        if _on_segment(a, b, point):
            return False  # Ring touching is conservatively rejected.
        if (a[1] > y) != (b[1] > y):
            if x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
                inside = not inside
    return inside


class _Geometry:
    def __init__(self):
        self.coordinate_count = 0
        self.comparisons = 0

    def comparison(self):
        self.comparisons += 1
        if self.comparisons > MAX_GEOMETRY_COMPARISONS:
            raise ValueError("Geometry is too complex to validate safely")

    def ring(self, value, transform):
        if not isinstance(value, list) or len(value) < 4:
            raise ValueError("Polygon rings need at least four closed coordinates")
        self.coordinate_count += len(value)
        if self.coordinate_count > MAX_COORDINATES:
            raise ValueError("Too many geometry coordinates")
        points = []
        for position in value:
            if not isinstance(position, (list, tuple)) or len(position) not in (2, 3):
                raise ValueError("Coordinates need longitude and latitude")
            values = [_number(item) for item in position]
            x, y = values[:2]
            if transform:
                try:
                    x, y = transform.transform(x, y, errcheck=True)
                except Exception as exc:
                    raise ValueError("Coordinates cannot be transformed to WGS84") from exc
            if not (math.isfinite(x) and math.isfinite(y) and -180 <= x <= 180 and -90 < y < 90):
                raise ValueError("Coordinates are outside WGS84 longitude/latitude bounds")
            points.append((x, y))
        if points[0] != points[-1] or len(set(points[:-1])) < 3:
            raise ValueError("Polygon ring is not closed or has too few distinct vertices")
        if any(a == b for a, b in zip(points, points[1:])):
            raise ValueError("Polygon ring has a zero-length edge")
        # Translate before summing to avoid cancellation at ordinary lon/lat scales.
        origin = points[0]
        area = sum((a[0] - origin[0]) * (b[1] - origin[1]) - (b[0] - origin[0]) * (a[1] - origin[1])
                   for a, b in zip(points, points[1:]))
        if area == 0:
            raise ValueError("Polygon ring has no area")
        segments = [(min(a[0], b[0]), max(a[0], b[0]), i, a, b)
                    for i, (a, b) in enumerate(zip(points, points[1:]))]
        active = []
        for start, end, index, a, b in sorted(segments):
            active = [item for item in active if item[1] >= start]
            for _, _, other, c, d in active:
                self.comparison()
                if abs(index - other) == 1 or {index, other} == {0, len(segments) - 1}:
                    # Adjacent edges may meet only at their shared endpoint.
                    if _cross(a, b, c) == 0 and _cross(a, b, d) == 0:
                        common = set((a, b)) & set((c, d))
                        if any(_on_segment(a, b, p) and p not in common for p in (c, d)) or any(
                                _on_segment(c, d, p) and p not in common for p in (a, b)):
                            raise ValueError("Polygon ring overlaps itself")
                    continue
                if _intersects(a, b, c, d):
                    raise ValueError("Polygon ring intersects itself")
            active.append((start, end, index, a, b))
        return points

    def boundaries_intersect(self, first, second):
        for a, b in zip(first, first[1:]):
            for c, d in zip(second, second[1:]):
                self.comparison()
                if _intersects(a, b, c, d):
                    return True
        return False

    def geometry(self, geometry, transform=None):
        if not isinstance(geometry, dict):
            raise ValueError("Feature needs a polygon geometry")
        transform = _transformer(geometry["crs"]) if "crs" in geometry else transform
        kind, values = geometry.get("type"), geometry.get("coordinates")
        if kind not in {"Polygon", "MultiPolygon"} or not isinstance(values, list) or not values:
            raise ValueError("Only nonempty Polygon and MultiPolygon geometry is supported")
        polygons = values if kind == "MultiPolygon" else [values]
        points, exteriors = [], []
        for polygon in polygons:
            if not isinstance(polygon, list) or not polygon:
                raise ValueError("Polygon needs an exterior ring")
            rings = [self.ring(ring, transform) for ring in polygon]
            outer = rings[0]
            for index, hole in enumerate(rings[1:], 1):
                if not _inside(hole[0], outer) or self.boundaries_intersect(outer, hole):
                    raise ValueError("Polygon hole lies outside or touches its exterior")
                for other in rings[1:index]:
                    if self.boundaries_intersect(hole, other) or _inside(hole[0], other) or _inside(other[0], hole):
                        raise ValueError("Polygon holes overlap")
            for exterior in exteriors:
                if self.boundaries_intersect(outer, exterior) or _inside(outer[0], exterior) or _inside(exterior[0], outer):
                    raise ValueError("MultiPolygon parts overlap or touch")
            exteriors.append(outer)
            points.extend(outer)
        return validate_bbox(_bbox(points))


def _geojson(data: bytes):
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("Invalid UTF-8 GeoJSON") from exc
    if not isinstance(value, dict):
        raise ValueError("GeoJSON must be an object")
    transform = _transformer(value["crs"]) if "crs" in value else None
    if value.get("type") == "FeatureCollection":
        features = value.get("features")
    elif value.get("type") == "Feature":
        features = [value]
    else:
        features = [{"type": "Feature", "geometry": value}]
    if not isinstance(features, list) or not 0 < len(features) <= MAX_FEATURES:
        raise ValueError("GeoJSON must contain 1 to 10000 features")
    geometry = _Geometry()
    boxes, zones = [], {}
    for feature in features:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError("FeatureCollection entries must be Features")
        current_transform = _transformer(feature["crs"]) if "crs" in feature else transform
        box = geometry.geometry(feature.get("geometry"), current_transform)
        boxes.append(box)
        zone = _zone_id(feature)
        if zone is not None:
            zones[zone] = merge_boxes([zones[zone], box]) if zone in zones else box
    return merge_boxes(boxes), zones, len(features)


def _csv(data: bytes):
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        headers = next(reader)
        normalized = [header.strip().lower() for header in headers]
        required = ["o_lon", "o_lat", "d_lon", "d_lat"]
        if len(set(normalized)) != len(normalized) or not set(required) <= set(normalized):
            raise ValueError("OD CSV requires O_lon,O_lat,D_lon,D_lat headers")
        indices = [normalized.index(key) for key in required]
        points = []
        count = 0
        for count, row in enumerate(reader, 1):
            if count > MAX_CSV_ROWS:
                raise ValueError("OD CSV exceeds 50000 rows")
            if len(row) != len(headers) or any(not item.strip() for item in row):
                raise ValueError("OD CSV contains an incomplete record")
            coords = [float(row[index].strip()) for index in indices]
            for lon, lat in (coords[:2], coords[2:]):
                if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 < lat < 90):
                    raise ValueError("OD CSV coordinates are outside WGS84 bounds")
                points.append((lon, lat))
        if not count:
            raise ValueError("OD CSV has no records")
        west, south, east, north = _bbox(points)
        lat_buffer = math.degrees(.1 / 6371.0088)
        lon_buffer = lat_buffer / math.cos(math.radians((south + north) / 2))
        return validate_bbox([west - lon_buffer, south - lat_buffer, east + lon_buffer, north + lat_buffer]), {}, count
    except (UnicodeError, csv.Error, StopIteration, OverflowError) as exc:
        raise ValueError("Invalid UTF-8 OD CSV") from exc


def _shapefile(data: bytes):
    import shapefile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_ZIP_FILES:
                raise ValueError("ZIP must contain at most 32 entries")
            total, names, datasets = 0, set(), {}
            for info in infos:
                name = info.filename
                path = PurePosixPath(name)
                mode = info.external_attr >> 16
                if ("\\" in name or "\x00" in name or path.is_absolute() or any(part in {"..", "."} for part in path.parts)
                        or re.match(r"^[A-Za-z]:", name) or stat.S_ISLNK(mode) or info.flag_bits & 1):
                    raise ValueError("ZIP contains an unsafe path or entry")
                if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                    raise ValueError("ZIP contains an unsupported file type")
                key = name.casefold()
                if key in names:
                    raise ValueError("ZIP contains duplicate names")
                names.add(key)
                total += info.file_size
                if total > MAX_UNCOMPRESSED_BYTES or info.file_size < 0:
                    raise ValueError("ZIP exceeds 50 MiB uncompressed")
                if info.is_dir():
                    continue
                suffix = path.suffix.lower()
                if suffix in {".shp", ".shx", ".dbf", ".prj"}:
                    datasets.setdefault(str(path.with_suffix("")).casefold(), {})[suffix] = info
            if len(datasets) != 1:
                raise ValueError("ZIP must contain exactly one Shapefile dataset")
            parts = next(iter(datasets.values()))
            if set(parts) != {".shp", ".shx", ".dbf", ".prj"}:
                raise ValueError("Shapefile requires matching .shp, .shx, .dbf and .prj files")
            buffers = {ext: archive.read(info) for ext, info in parts.items()}
        transform = _transformer(buffers[".prj"].decode("utf-8-sig"))
        reader = shapefile.Reader(shp=io.BytesIO(buffers[".shp"]), shx=io.BytesIO(buffers[".shx"]),
                                  dbf=io.BytesIO(buffers[".dbf"]))
        if reader.shapeType not in {shapefile.POLYGON, shapefile.POLYGONZ, shapefile.POLYGONM}:
            raise ValueError("Shapefile must contain polygons")
        if not 0 < len(reader) <= MAX_FEATURES or reader.numRecords != reader.numShapes:
            raise ValueError("Shapefile must contain 1 to 10000 complete polygon records")
        boxes, zones = [], {}
        geometry = _Geometry()
        for item in reader.iterShapeRecords():
            shape = item.shape
            if shape.shapeType not in {shapefile.POLYGON, shapefile.POLYGONZ, shapefile.POLYGONM}:
                raise ValueError("Shapefile contains a non-polygon record")
            # Shapefile winding varies in exports; classify rings by containment.
            starts = list(shape.parts) + [len(shape.points)]
            rings = [geometry.ring(list(shape.points[a:b]), transform) for a, b in zip(starts, starts[1:])]
            if not rings:
                raise ValueError("Shapefile contains an empty geometry")
            for index, first in enumerate(rings):
                for other in rings[:index]:
                    if geometry.boundaries_intersect(first, other):
                        raise ValueError("Shapefile polygon rings intersect or touch")
            box = validate_bbox(_bbox([point for ring in rings for point in ring]))
            boxes.append(box)
            zone = _zone_id({"properties": item.record.as_dict()})
            if zone is not None:
                zones[zone] = merge_boxes([zones[zone], box]) if zone in zones else box
        reader.close()
        return merge_boxes(boxes), zones, len(boxes)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Invalid or unsupported zipped Shapefile") from exc


def parse_upload(data: bytes, suffix: str) -> dict:
    if not isinstance(data, bytes) or not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Upload must contain 1 byte to 10 MiB")
    parsers = {".geojson": ("geojson", _geojson), ".json": ("geojson", _geojson),
               ".csv": ("od_csv", _csv), ".zip": ("shapefile", _shapefile)}
    if suffix not in parsers:
        raise ValueError("Supported uploads are GeoJSON, OD CSV and zipped Shapefile")
    kind, parser = parsers[suffix]
    try:
        box, zones, count = parser(data)
    except (RecursionError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError("Invalid upload structure") from exc
    modes = ["od_extent"] if kind == "od_csv" else ["polygon"]
    if zones:
        modes.append("taz_extent")
    return {"kind": kind, "bbox": box, "available_modes": modes, "zone_ids": list(zones),
            "feature_count": count, "crs": "EPSG:4326", "zones": zones}


def upload_limit(filename):
    return 64 * 1024 * 1024 if (filename or '').lower().endswith(('.net.xml', '.rou.xml')) else MAX_UPLOAD_BYTES
