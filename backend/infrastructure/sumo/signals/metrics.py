from statistics import fmean, stdev
from xml.etree import ElementTree as ET

METRICS = {'att':'平均行程时间 (秒)', 'awt':'平均等待时间 (秒)',
           'aql':'平均排队长度 (辆/车道)', 'completion':'完成率 (%)'}


def measure(path, queued, lane_steps, teleports, collisions):
    planned = inserted = arrived = duration = waiting = 0
    for _, item in ET.iterparse(path):
        if item.tag == 'tripinfo':
            planned += 1
            inserted += float(item.get('depart')) >= 0
            if float(item.get('arrival')) >= 0 and not item.get('vaporized'):
                arrived += 1
                duration += float(item.get('duration'))
                waiting += float(item.get('waitingTime'))
            item.clear()
    if not planned or not inserted:
        raise ValueError('所选时段没有车辆进入路网，请检查车流与仿真起止时间。')
    return dict(planned=planned, inserted=inserted, arrived=arrived, running=inserted-arrived,
                pending=planned-inserted, teleports=teleports, collisions=collisions,
                att=duration/arrived if arrived else None, awt=waiting/arrived if arrived else None,
                aql=queued/lane_steps, completion=100*arrived/planned)


def summarize(rows, baseline):
    summary = []
    for key in dict.fromkeys(row['strategy'] for row in rows):
        group = [r for r in rows if r['strategy'] == key]
        record = dict(strategy=key, runs=len(group))
        for metric in METRICS:
            values = [row[metric] for row in group if row[metric] is not None]
            record[metric] = fmean(values) if len(values) == len(group) else None
            record[metric+'_std'] = stdev(values) if len(values)>1 and len(values)==len(group) else None
        summary.append(record)
    base = next(row for row in summary if row['strategy']==baseline)
    for row in summary:
        for m in METRICS:
            a, b = row[m], base[m]
            row[m+'_delta'] = (None if a is None or b is None else
                               a-b if m=='completion' else (a-b)*100/b if b else None)
    return summary
