"""Bounded file evidence. Raw rows and filesystem paths never enter planner context."""
import csv
import hashlib
import io
import math
from contextlib import contextmanager
from contextvars import ContextVar


# Only rename columns. Never transform values, infer units or strip leading zeroes.
ALIASES = {
    "起点经度": "origin_lon", "起点纬度": "origin_lat", "终点经度": "destination_lon",
    "终点纬度": "destination_lat", "出发地经度": "origin_lon", "出发地纬度": "origin_lat",
    "目的地经度": "destination_lon", "目的地纬度": "destination_lat",
    "起点分区": "origin_zone", "终点分区": "destination_zone",
    "起点分区编号": "origin_zone", "终点分区编号": "destination_zone",
    "起点道路": "origin_edge", "终点道路": "destination_edge",
    "车辆数": "vehicle_count", "出行量": "vehicle_count", "车辆数量": "vehicle_count",
    "车辆编号": "vehicle_id", "时间戳": "timestamp", "经度": "lon", "纬度": "lat",
    "检测器编号": "detector_id", "车道编号": "lane_id", "位置(米)": "pos_m",
    "计数": "count", "道路编号": "edge_id", "转向比例": "probability",
    "上游道路": "from_edge", "下游道路": "to_edge", "入口道路": "source_edge",
    "开始时间(秒)": "begin", "结束时间(秒)": "end", "出发时间(秒)": "depart",
    "start_lon": "origin_lon", "start_lat": "origin_lat",
    "end_lon": "destination_lon", "end_lat": "destination_lat",
}
COORDS = dict(origin_lon="O_lon", origin_lat="O_lat", destination_lon="D_lon", destination_lat="D_lat")
MARKERS = {
    "edge_od": [{"origin_edge", "destination_edge"}],
    "od_data": [{"origin_lon", "destination_lon"}, {"O_lon", "D_lon"}],
    "od_matrix": [{"origin_zone", "destination_zone"}],
    "inflows": [{"source_edge"}],
    "turns": [{"from_edge", "to_edge", "probability"}],
    "gps": [{"vehicle_id", "timestamp"}],
    "detectors": [{"detector_id", "lane_id", "pos_m"}],
    "counts": [{"count"}, {"Detector", "Time", "qPKW"}],
}
FIELDS = frozenset(ALIASES.values()) | frozenset(COORDS.values()) | {"rate_vph", "via_edge_ids"}
_NAMES = {f.replace("_", "").lower(): f for f in FIELDS}
_NAMES.update({k.replace("_", "").lower(): v for k, v in ALIASES.items()})
_CACHE = ContextVar("input_evidence", default=None)


@contextmanager
def intake():
    token = _CACHE.set({})
    try:
        yield
    finally:
        _CACHE.reset(token)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verify_read(path, data):
    """A path cannot silently switch contents between planning and task binding."""
    cache = _CACHE.get()
    if cache is not None:
        key = ("file", path)
        current = digest(data)
        if cache.setdefault(key, current) != current:
            raise ValueError("文件在分析后发生变化，请重新提供文件。")


def csv_view(data, *, region=False, proposed=None):
    cache = _CACHE.get()
    key = ("table", digest(data), region, tuple(sorted((proposed or {}).items())))
    if cache is not None and key in cache:
        return cache[key]
    result = _map_columns(data, region, proposed)
    if cache is not None:
        cache[key] = result
    return result


def _map_columns(data, region, proposed):
    """Use a single strict header mapping for inspection and the verified execution copy."""
    try:
        text = data.decode("utf-8-sig")
        first = text.partition("\n")[0]
        delimiter = ";" if first.count(";") > first.count(",") else ","
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        fields = next(reader)
    except (UnicodeError, csv.Error, StopIteration) as exc:
        raise ValueError("CSV 需要有效的 UTF-8 表头。") from exc
    if not fields or len(fields) > 256 or any(not f.strip() or not f.isprintable() or len(f) > 160 for f in fields):
        raise ValueError("CSV 表头缺失或过长。")
    mapping, names = {}, []
    proposed = proposed or {}
    if set(proposed) - set(fields) or set(proposed.values()) - FIELDS:
        raise ValueError("列映射不属于当前表头或允许的字段。")
    for raw in fields:
        key = raw.strip().replace(" ", "").replace("-", "").replace("_", "").lower()
        known = _NAMES.get(key)
        if raw in proposed and known and known != proposed[raw]:
            raise ValueError("已有明确含义的字段不能重新解释。")
        name = known or proposed.get(raw, raw.strip())
        if region:
            name = COORDS.get(name, name)
        names.append(name)
        if raw != name:
            mapping[raw] = name
    if len(mapping) > 64:
        raise ValueError("CSV 映射列太多，请只保留相关字段。")
    if len(set(names)) != len(names) or any(a in names and b in names for a, b in COORDS.items()):
        raise ValueError("CSV 字段重复或映射冲突，请明确每一列的用途。")
    if not mapping and (not region or delimiter == ","):
        return data, mapping, names
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter="," if region else delimiter)
    writer.writerow(names)
    try:
        writer.writerows(reader)
    except csv.Error as exc:
        raise ValueError("CSV 记录格式有误。") from exc
    return buf.getvalue().encode(), mapping, names


def candidates(names):
    return [role for role, groups in MARKERS.items() if any(g <= set(names) for g in groups)]


def region_profile(data, suffix, *, proposed=None):
    from .parsing import parse_upload
    cache = _CACHE.get()
    key = (digest(data), suffix, tuple(sorted((proposed or {}).items())))
    if cache is not None and key in cache:
        return cache[key].copy()
    body, mapping = data, {}
    if suffix == ".csv":
        body, mapping, _ = csv_view(data, region=True, proposed=proposed)
    info = parse_upload(body, suffix)
    if mapping:
        info["mapping"] = mapping
    if cache is not None:
        cache[key] = info
    return info.copy()


def temporal_extent(data, fields):
    keys = set(fields).intersection(("begin", "end", "depart", "timestamp"))
    if not keys:
        return {}
    text = data.decode("utf-8-sig")
    first = text.partition("\n")[0]
    start, end = math.inf, -math.inf
    for row in csv.DictReader(io.StringIO(text), delimiter=";" if first.count(";") > first.count(",") else ","):
        for key in keys:
            try:
                value = float(row[key])
            except (ValueError, TypeError, KeyError):
                return {}
            if not math.isfinite(value):
                return {}
            start, end = min(start, value), max(end, value)
    return {"time_range": [start, end]} if start <= end else {}


def evidence(record):
    result = {k: record[k] for k in ("format", "kind", "available_modes", "feature_count", "bbox",
                                     "crs", "records", "mapping", "time_range") if k in record}
    if "columns" in record:
        result.update(columns=record["columns"][:24], candidate_roles=candidates(record["columns"]))
    meta = record.get("metadata") or {}
    result.update({k: meta[k] for k in ("nodes", "edges", "vehicles", "area_mode")
                   if isinstance(meta.get(k), (int, str))})
    return result
