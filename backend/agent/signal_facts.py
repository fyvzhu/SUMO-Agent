"""Generate citable clauses from the same full-precision observations as the result card."""

import re

from backend.infrastructure.sumo.signals.metrics import EXTRA, METRICS, ordered

LABEL = {k: v.split(' (')[0] for k, v in {**METRICS, **EXTRA}.items()}
LABEL.update(seconds='服务端耗时', arrived='到达车辆数')
UNIT = {k: v.split('(')[1][:-1] for k, v in {**METRICS, **EXTRA}.items()}
UNIT.update(seconds='秒', arrived='辆')
PRECISION = dict(seconds=3, completion=4, arrived=0)


def amount(metric, value):
    digits = PRECISION.get(metric, 2)
    if value and round(abs(value), digits) == 0:
        return f'不足 {10**-digits:.{digits}f} {UNIT[metric]}'
    return f'{value:.{digits}f} {UNIT[metric]}'


def evidence(info, objective):
    t = info['timing']
    facts = {
        k: f'{label}为 {t[k+"_seconds"]:.3f} 秒'
        for k, label in (
            ('total', '远程调用总耗时'),
            ('submit', '上传提交耗时'),
            ('wait', '等待评测耗时'),
            ('download', '下载耗时'),
        )
    }
    facts['window'] = f"仿真时段为 {info['begin']} 至 {info['end']} 秒"
    facts['seed'] = f"每种策略仅运行一次，随机种子为 {info['seeds'][0]}"
    for key, label in (('flow', '车流'), ('vehicle', '车辆'), ('trip', '出行')):
        if key in info['scene']:
            facts['scene.' + key] = f"输入包含 {info['scene'][key]} 条{label}定义"
    strategies = {}
    changes = {}
    baseline = info['labels'][info['baseline']]
    for i, row in enumerate(info['summary'], 1):
        sid = f's{i}'
        key = row['strategy']
        name = info['labels'][key]
        values = {m: row[m] for m in LABEL if row.get(m) is not None}
        values['arrived'] = row['completed_vehicles']
        if key in t['algorithm_seconds']:
            values['seconds'] = t['algorithm_seconds'][key]
        strategies[sid] = dict(id=key, name=name, kind=info['kinds'][key], values=values)
        for m, v in values.items():
            facts[f'{sid}.{m}'] = f'{name}的{LABEL[m]}为 {amount(m,v)}'
            delta = row.get(m + '_delta')
            if key == info['baseline'] or delta is None:
                continue
            change = '持平'
            if delta:
                size = (
                    amount(m, abs(delta))
                    if m == 'completion'
                    else (f'{abs(delta):.2f}%' if abs(delta) >= 0.005 else '不足 0.01%')
                )
                change = ('增加' if delta > 0 else '减少') + size
            changes[f'{sid}.{m}.delta'] = change
            facts[f'{sid}.{m}.delta'] = f'与{baseline}相比，{name}的{LABEL[m]}{change}'

    orders = {}
    leaders = {}
    for m in LABEL:
        values = {sid: s['values'][m] for sid, s in strategies.items() if m in s['values']}
        if not values:
            continue
        ranks = ordered(values, m)
        if info['scene'].get('multi_green') and len(values) >= 2:
            orders[m] = ranks
        if m in METRICS:
            winners = [sid for sid in values if strategies[sid]['id'] in info['best_by_metric'][m]]
        elif m in ('seconds', 'arrived') and len(values) == len(strategies) and m in orders:
            winners = [sid for sid, rank in ranks.items() if rank == 1]
        else:
            continue
        if not winners:
            continue
        leaders[m] = winners
        names = '、'.join(strategies[sid]['name'] for sid in winners)
        target = {'seconds': '最短', 'completion': '最高', 'arrived': '最多'}.get(m, '最低')
        tied = '并列' if len(winners) > 1 else ''
        scope = '有效观测中，' if len(values) < len(strategies) else '本次实验中，'
        facts[f'best.{m}'] = f'{scope}{names}的{LABEL[m]}{tied}{target}，为 {amount(m,values[winners[0]])}'
        facts[f'pick.{m}'] = (
            f'若优先考虑{LABEL[m]}，建议选择{names}'
            if len(winners) == 1
            else (f'按{LABEL[m]}比较，{names}并列，应结合其他指标选择')
        )
    primary = info['primary']
    if not info['best_by_metric'][primary]:
        facts['no_rank'] = info['ranking'].rstrip('。')
    return dict(
        objective=objective,
        primary=primary,
        baseline=baseline,
        scene=info['scene'],
        seed=info['seeds'][0],
        strategies=strategies,
        ranks=orders,
        leaders=leaders,
        changes=changes,
        facts=facts,
    )


def resolve(data, key):
    if key in data['facts']:
        return data['facts'][key]
    pair = re.fullmatch(r'(s\d+)\.(\w+)\.vs\.(s\d+)', key)
    if not pair or pair[1] == pair[3]:
        raise KeyError(key)
    left, metric, right = pair.groups()
    a, b = (data['strategies'][sid] for sid in (left, right))
    diff = a['values'][metric] - b['values'][metric]
    if not diff:
        return f"{a['name']}与{b['name']}的{LABEL[metric]}相同"
    direction = '多' if diff > 0 else '少'
    return f"{a['name']}的{LABEL[metric]}比{b['name']}{direction} {amount(metric,abs(diff))}"


def statements(data, keys):
    """Keep related claims together and state a repeated subject only once per point."""
    refs = {key: resolve(data, key) for key in keys}
    picks = {}
    base = f"与{data['baseline']}相比"
    for metric, winners in data['leaders'].items():
        best, pick = 'best.' + metric, 'pick.' + metric
        if best in refs:
            refs.pop(pick, None)
        if len(winners) != 1:
            continue
        sid = winners[0]
        if pick in refs:
            picks.setdefault(sid, []).append(metric)
        if best not in refs:
            continue
        value = sid + '.' + metric
        refs.pop(value, None)
        delta = value + '.delta'
        if refs.pop(delta, None):
            refs[best] += '，' + base + data['changes'][delta]

    for sid, metrics in picks.items():
        if len(metrics) < 2:
            continue
        for metric in metrics:
            del refs['pick.' + metric]
        labels = '、'.join(LABEL[m] for m in metrics)
        refs['pick.' + metrics[0]] = f"若优先考虑{labels}，建议选择{data['strategies'][sid]['name']}"

    # A shared baseline applies to all changes in the same sentence.
    changes = [key for key in refs if key.endswith('.delta')]
    if len(changes) > 1:
        clauses = []
        for key in changes:
            sid, metric, _ = key.split('.')
            clauses.append(data['strategies'][sid]['name'] + '的' + LABEL[metric] + data['changes'][key])
        refs[changes[0]] = base + '，' + '，'.join(clauses)
        for key in changes[1:]:
            del refs[key]
    # A single strategy may lead on multiple metrics in the same finding.
    for winner in data['strategies'].values():
        prefix = '本次实验中，' + winner['name'] + '的'
        matches = [k for k in refs if k.startswith('best.') and refs[k].startswith(prefix)]
        for key in matches[1:]:
            refs[matches[0]] += '，' + refs.pop(key).removeprefix(prefix)
    return [value + '。' for value in refs.values()]
