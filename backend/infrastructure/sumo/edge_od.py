"""Edge OD rows shared by confirmation and native SUMO flow generation."""
from dataclasses import dataclass
from .traffic_io import number, require, table


@dataclass(frozen=True)
class EdgeOD:
    line: int
    origin: str
    destination: str
    begin: float
    end: float
    count: int | None
    rate: float | None


def read_edge_od(path, request, has_edge):
    records = []
    for line, row in enumerate(table(path), 2):
        try:
            require(row, ['origin_edge', 'destination_edge'])
            origin, destination = row['origin_edge'], row['destination_edge']
            for edge in (origin, destination):
                if edge.startswith(':') or not has_edge(edge):
                    raise ValueError(f'路网中找不到可用的 Edge ID「{edge}」')
            if 'begin' in row or 'end' in row:
                require(row, ['begin', 'end'])
            begin = number(row.get('begin', request.begin), '开始时间')
            end = number(row.get('end', request.end), '结束时间')
            if not 0 <= begin < end:
                raise ValueError('时段需要满足 0 ≤ begin < end')
            count, rate = row.get('vehicle_count'), row.get('rate_vph')
            if bool(count) == bool(rate):
                raise ValueError('vehicle_count 和 rate_vph 每行必须且只能填一项')
            if count:
                value = number(count, '车辆总数')
                if not value.is_integer() or value <= 0:
                    raise ValueError('vehicle_count 必须为正整数')
                records.append(EdgeOD(line, origin, destination, begin, end, int(value), None))
            else:
                value = number(rate, '小时流率')
                if value <= 0:
                    raise ValueError('rate_vph 必须大于 0')
                records.append(EdgeOD(line, origin, destination, begin, end, None, value))
        except ValueError as exc:
            raise ValueError(f'Edge OD CSV 第{line}行：{exc}') from exc
    return sorted(records, key=lambda r: r.begin)


def batch_summary(records):
    summary = dict(input_records=len(records), begin=records[0].begin, end=max(r.end for r in records))
    if all(r.count is not None for r in records):
        summary['expected_exact_count'] = sum(r.count for r in records)
    return summary
