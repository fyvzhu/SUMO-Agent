"""Read-only planned demand statistics and bounded, self-contained chat charts."""
from collections import Counter
from decimal import Decimal, InvalidOperation
from itertools import pairwise
import math

from .traffic_catalog import CLASS_NAMES, match_road


_MAP_EDGES = 180
_MAX_BINS = 96
_TURN = {"l": "左转", "s": "直行", "r": "右转", "t": "掉头"}


def _sample(values, count):
    if len(values) <= count:
        return values
    return [values[round(i * (len(values) - 1) / (count - 1))] for i in range(count)]


def _item(label, count):
    return {"label": label if len(label) <= 100 else label[:99] + "…", "count": count}


def _map(net, kind, title, rows):
    """Crop to the selected area. Coordinates are north-up in a 440 × 220 SVG."""
    if not rows:
        return None
    items = [{**_item(label, count), "points": _sample(points, 8)} for label, count, points in rows]
    xs, ys = zip(*(point for item in items for point in item["points"]))
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    scale = min(376 / max(max(xs) - min(xs), 1), 168 / max(max(ys) - min(ys), 1))

    def project(points):
        return [[round(220 + (x - cx) * scale, 1), round(110 - (y - cy) * scale, 1)]
                for x, y in points]

    for item in items:
        item["points"] = project(item["points"])
    nearby = []
    for edge in net.getEdges():
        if edge.getID().startswith(":"):
            continue
        shape = edge.getShape()
        if any(abs(x - cx) * scale <= 220 and abs(y - cy) * scale <= 110 for x, y in shape):
            nearby.append(shape)
    return {"kind": kind, "title": title, "items": items,
            "context": [project(_sample(shape, 5)) for shape in _sample(nearby, 140)]}


def _edges(net, kind, title, counts):
    if len(counts) > _MAP_EDGES:
        title += f"（显示数量最多的 {_MAP_EDGES} 段）"
    rows = [(eid, count, net.getEdge(eid).getShape()) for eid, count in counts.most_common(_MAP_EDGES)]
    return _map(net, kind, title, rows)


def _od_map(net, pairs):
    rows = [(f"{a} → {b}", n, [net.getEdge(a).getShape()[0], net.getEdge(b).getShape()[-1]])
            for (a, b), n in pairs]
    return _map(net, "od", "计划起终点连线（示意）", rows)


def _path_note(vehicles):
    missing = sum(not v.edges for v in vehicles)
    return f"有 {missing} 辆未指定完整路线，未计入道路和转向统计。" if missing else ""


def _type_list(counts, limit=10):
    top = counts.most_common(limit)
    if len(counts) > limit:
        top.append(("其他", counts.total() - sum(n for _, n in top)))
    return [_item(label, n) for label, n in top]


def _seconds(value):
    return format(Decimal(str(value)).normalize(), "f")


def _vehicle_total(net, vehicles):
    times = [v.depart for v in vehicles if v.depart is not None]
    edges = Counter()
    for vehicle in vehicles:
        edges.update(dict.fromkeys(vehicle.edges, 1))
    lines = [
        "车辆总数", "",
        "1. 车辆概况",
        f"- 车辆总数：{len(vehicles)} 辆",
        "",
        "2. 发车时间",
    ]
    if times:
        lines.extend([f"- 最早发车时间：{_seconds(min(times))} 秒",
                      f"- 最晚发车时间：{_seconds(max(times))} 秒"])
    else:
        lines.append("- 暂无明确的计划发车时间")
    if len(times) < len(vehicles):
        lines.append(f"- {len(vehicles) - len(times)} 辆发车时间未定。")
    lines.extend(["", "3. 道路车流"])
    if edges:
        eid, count = edges.most_common(1)[0]
        lines.extend([f"- 途经车辆最多的路段：{eid}", f"- 途经车辆数量：{count} 辆"])
    else:
        lines.append("- 暂无完整的计划路线可供统计")
    if note := _path_note(vehicles):
        lines.append(f"- {note}")
    return "\n".join(lines), _edges(net, "heatmap", "各路段计划途经车辆数", edges)


def _types(vehicles):
    classes = Counter(v.vclass for v in vehicles)
    type_ids = Counter(v.type_id for v in vehicles)
    total = len(vehicles)
    items = _type_list(classes)
    lines = [
        "车型分布",
        f"- 计划车辆总数：{total} 辆",
        f"- 车辆类别数量：{len(classes)} 种",
        f"- 车型编号数量：{len(type_ids)} 种",
    ]
    for title, rows, names in [("车辆类别（vClass）", items, CLASS_NAMES),
                               ("车型编号（vType）", _type_list(type_ids), {})]:
        if not rows:
            continue
        lines.extend(["", title])
        for row in rows:
            key, count = row["label"], row["count"]
            label = f"{names[key]}（{key}）" if key in names else f"{key} "
            percent = f"{100 * count / total:.2f}".rstrip("0").rstrip(".")
            lines.append(f"- {label}{count} 辆，占比 {percent}%")
    return "\n".join(lines), {"kind": "donut", "title": "计划车型占比", "items": items}


def _departures(vehicles, interval):
    if isinstance(interval, bool) or not isinstance(interval, (float, int)) or not math.isfinite(interval) or interval <= 0:
        raise ValueError("请提供正数发车统计间隔，单位为秒。")
    # The XML times and the requested interval are decimal seconds. Binary
    # division would place a departure at 0.3 in the [0.2, 0.3) bin.
    step = Decimal(str(interval))
    try:
        bins = Counter(int(Decimal(str(v.depart)) // step) for v in vehicles if v.depart is not None)
    except InvalidOperation as exc:
        raise ValueError("发车统计间隔过小，请增大间隔。") from exc
    text = f"按每 {_seconds(step)} 秒统计，有明确计划发车时间的车辆共 {bins.total()} 辆。"
    if len(vehicles) != bins.total():
        text += f"另有 {len(vehicles) - bins.total()} 辆发车时间未定。"
    if not bins:
        return text, None
    first, last = min(bins), max(bins)
    peak, count = bins.most_common(1)[0]
    text += f"发车高峰在 [{_seconds(peak * step)}, {_seconds((peak + 1) * step)}) 秒，共 {count} 辆。"
    # Avoid a dense allocation over a possibly huge time span. Preserve the
    # original peak calculation and total when grouping the display bins.
    stride = (last - first) // _MAX_BINS + 1
    grouped = Counter()
    for bucket, n in bins.items():
        grouped[(bucket - first) // stride] += n
    if stride > 1:
        text += f"图中每 {stride} 个时段合并显示。"
    items = [_item(f"{_seconds(i * step)}–{_seconds(min(i + stride, last + 1) * step)}", grouped[k])
             for k, i in enumerate(range(first, last + 1, stride))]
    if 1 < len(items) <= 12:
        text += "\n" + "、".join(f"{item['label']} 秒 {item['count']} 辆" for item in items) + "。"
    return text, {"kind": "bars", "title": "分时段计划发车量（秒）", "items": items}


def _od(net, vehicles):
    counts = Counter((v.origin, v.destination) for v in vehicles)
    pairs = counts.most_common(10)
    lines = [
        "OD 分布",
        f"- 计划车辆总数：{len(vehicles)} 辆",
        f"- 起点数量：{len({a for a, _ in counts})} 个",
        f"- 终点数量：{len({b for _, b in counts})} 个",
        f"- 起终点组合（OD）：{len(counts)} 组",
    ]
    if len(counts) > len(pairs):
        lines.append("以下为车辆数最多的 10 组。")
    lines.extend(f"{a} → {b}　{n} 辆" for (a, b), n in pairs)
    return "\n".join(lines), _od_map(net, pairs)


def _usage(catalog, vehicles, road):
    ids = match_road(catalog, road)
    counts = Counter({eid: 0 for eid in sorted(ids)})
    total = 0
    for v in vehicles:
        matched = ids.intersection(v.edges)
        if matched:
            total += 1
            counts.update(matched)
    text = f"{road} 匹配 {len(ids)} 个路段。有明确路线的车辆中，计划途经该道路的共 {total} 辆，同车只计一次。"
    return text + _path_note(vehicles), _edges(catalog.net, "edge", "所选路段及计划途经车辆数", counts), total


def _route(net, vehicles, identifier):
    v = next((v for v in vehicles if v.id == identifier), None)
    if v is None:
        raise ValueError(f"车流中找不到车辆 {identifier}，请核对车辆 ID。")
    depart = f"{_seconds(v.depart)} 秒" if v.depart is not None else "时间未定"
    text = f"车辆 {v.id}（{v.type_id}，{v.vclass}）计划发车 {depart}。"
    if not v.edges:
        return (text + f"只指定了起终点 {v.origin} → {v.destination}，尚未确定途经路线。",
                _od_map(net, [((v.origin, v.destination), 1)]))
    text += f"计划路线共 {len(v.edges)} 段。\n" + " → ".join(v.edges)
    title = "计划行驶路线" + ("（抽样显示）" if len(v.edges) > _MAP_EDGES else "")
    rows = [(eid, 1, net.getEdge(eid).getShape()) for eid in _sample(v.edges, _MAP_EDGES)]
    return text, _map(net, "route", title, rows)


def _approach(edge):
    # Use the final tangent on curved approaches, looking back from the stop line.
    shape = edge.getShape()
    x, y = shape[-1]
    for xx, yy in reversed(shape[:-1]):
        dx, dy = xx - x, yy - y
        if dx or dy:
            if abs(dx) > abs(dy):
                return "东" if dx > 0 else "西"
            return "北" if dy > 0 else "南"
    return ""


def _turns(net, vehicles, junction, approach):
    if not net.hasNode(junction):
        raise ValueError(f"路网中找不到路口 {junction}，请核对路口 ID。")
    incoming = {e.getID(): e for e in net.getNode(junction).getIncoming() if not e.getID().startswith(":")}
    if approach:
        if approach in incoming:
            incoming = {approach: incoming[approach]}
        else:
            side = approach.removesuffix("道").removesuffix("进口").removesuffix("侧")
            incoming = {k: e for k, e in incoming.items() if side and _approach(e) == side}
        if not incoming:
            raise ValueError(f"{approach} 不是路口 {junction} 的进口，请核对进口方向或路段 ID。")
    directions = {}
    for eid, edge in incoming.items():
        for target, connections in edge.getOutgoing().items():
            turns = {_TURN.get(c.getDirection().lower(), "未分类") for c in connections}
            directions[eid, target.getID()] = turns.pop() if len(turns) == 1 else "未分类"
    counts = Counter(directions.get((a, b), "未分类") for v in vehicles for a, b in pairwise(v.edges)
                     if a in incoming)
    total = counts.total()
    text = f"路口 {junction} {approach}计划通过 {total} 车次。"
    if not total:
        return text + "没有可统计的转向。" + _path_note(vehicles), None
    items = [_item(name, counts[name]) for name in (*_TURN.values(), "未分类") if counts[name]]
    text += "、".join(f"{i['label']} {i['count']} 车次（{i['count']/total:.1%}）" for i in items) + "。"
    return text + _path_note(vehicles), {"kind": "turns", "title": "计划转向占比", "items": items}


def query_demand(catalog, options: dict) -> dict:
    """Use only the checked network and demand snapshot supplied by the caller."""
    def required(key, label):
        value = options.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("请提供" + label + "。")
        return value.strip()

    vehicles = tuple(catalog.vehicles)
    net = catalog.net
    match options.get("operation"):
        case "vehicle_total":
            result = _vehicle_total(net, vehicles)
        case "vehicle_types":
            result = _types(vehicles)
        case "time_distribution":
            result = _departures(vehicles, options.get("interval", 900))
        case "od_distribution":
            result = _od(net, vehicles)
        case "edge_usage":
            result = _usage(catalog, vehicles, required("road", "道路名称或路段 ID"))
        case "vehicle_route":
            result = _route(net, vehicles, required("vehicle_id", "车辆 ID"))
        case "turn_ratio":
            result = _turns(net, vehicles, required("junction_id", "路口 ID"), (options.get("approach") or "").strip())
        case _:
            raise ValueError("不支持该车流查询。")
    chart = result[1]
    if options.get("operation") in {"vehicle_types", "time_distribution"}:
        expected = len(vehicles) if options["operation"] == "vehicle_types" else sum(
            v.depart is not None for v in vehicles)
        if sum(item["count"] for item in (chart or {}).get("items", [])) != expected:
            raise ValueError("车流分组汇总与源文件不一致")
    totals = {"vehicle_count": len(vehicles)}
    if options.get("operation") == "edge_usage":
        totals["matching_vehicles"] = result[2]
    return {"text": result[0], "chart": chart, "totals": totals}
