"""Bounded, north-up chat maps for previously selected demand objects."""
from .metrics_visualization import item as chart_item

_MAP_EDGES = 180


def _sample(values, count):
    if len(values) <= count:
        return values
    return [values[round(i * (len(values) - 1) / (count - 1))] for i in range(count)]


def _map(net, kind, title, rows):
    """Crop to the selected area. Coordinates are north-up in a 440 × 220 SVG."""
    if not rows:
        return None
    items = [{**chart_item(label, count), "points": _sample(points, 8)} for label, count, points in rows]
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


def edges(net, kind, title, counts):
    if len(counts) > _MAP_EDGES:
        title += f"（显示数量最多的 {_MAP_EDGES} 段）"
    rows = [(eid, count, net.getEdge(eid).getShape()) for eid, count in counts.most_common(_MAP_EDGES)]
    return _map(net, kind, title, rows)


def od_map(net, pairs):
    rows = [(f"{a} → {b}", n, [net.getEdge(a).getShape()[0], net.getEdge(b).getShape()[-1]])
            for (a, b), n in pairs]
    return _map(net, "od", "计划起终点连线（示意）", rows)


def route(net, edge_ids):
    title = "计划行驶路线" + ("（抽样显示）" if len(edge_ids) > _MAP_EDGES else "")
    rows = [(eid, 1, net.getEdge(eid).getShape()) for eid in _sample(edge_ids, _MAP_EDGES)]
    return _map(net, "route", title, rows)
