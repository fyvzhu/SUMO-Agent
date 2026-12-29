"""Single-run MyLight observations and comparisons at full precision."""
from math import isclose

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, PositiveFloat

METRICS = {'att':'平均行程时间 (秒)', 'awt':'平均等待时间 (秒)',
           'aql':'平均排队长度 (辆/交叉口)', 'completion':'完成率 (辆/秒)'}


EXTRA = {'speed':'平均速度 (米/秒)', 'intersection_delay':'路口延误 (秒)', 'trip_delay':'行程损失时间 (秒)'}


class Episode(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    seed: int
    simulation_seconds: PositiveFloat
    completed_vehicles: NonNegativeInt
    att: NonNegativeFloat | None = Field(alias='ATT')
    awt: NonNegativeFloat | None = Field(alias='AWT')
    aql: NonNegativeFloat | None = Field(alias='AQL')
    speed: NonNegativeFloat | None = Field(None, alias='Speed')
    intersection_delay: NonNegativeFloat | None = Field(None, alias='Intersection Delay')
    trip_delay: NonNegativeFloat | None = Field(None, alias='Trip Delay')
    completion: NonNegativeFloat = Field(alias='Trip Completion Rate')


class Measurements(BaseModel):
    episodes: list[Episode] = Field(min_length=1, max_length=1)

    def row(self, strategy, params):
        episode = self.episodes[0]
        if episode.seed != params.seeds[0]:
            raise ValueError('返回的评测种子与请求不一致。')
        if episode.simulation_seconds != params.end - params.begin:
            raise ValueError('返回的仿真时长与请求不一致。')
        if not isclose(episode.completion, episode.completed_vehicles / episode.simulation_seconds):
            raise ValueError('完成率与本次到达车辆数、仿真时长不一致。')
        row = episode.model_dump()
        if not episode.completed_vehicles:
            row['att'] = row['awt'] = row['trip_delay'] = None
        return dict(strategy=strategy, **row)


def ordered(values, metric):
    """Competition ranks for observed values only, in preferred order."""
    positions = {}
    keys = sorted(values, key=values.get, reverse=metric in ('completion','arrived','speed'))
    return {key: positions.setdefault(values[key], i) for i,key in enumerate(keys,1)}


def compare(rows, baseline, primary, multi_green):
    """Rank valid observations only. Equal values share a rank, including first place."""
    base = next(row for row in rows if row['strategy'] == baseline)
    metrics = [*METRICS, *(m for m in EXTRA if any(row.get(m) is not None for row in rows))]
    summary = []
    for row in rows:
        record = dict(strategy=row['strategy'], completed_vehicles=row['completed_vehicles'], rank=None)
        for m in metrics:
            a, b = row.get(m), base.get(m)
            record[m] = a
            record[m+'_delta'] = (None if a is None or b is None else
                                  a-b if m == 'completion' else (a-b)*100/b if b else None)
        summary.append(record)

    best = {m: [] for m in METRICS}
    for m in METRICS:
        values = {r['strategy']: r[m] for r in summary if r[m] is not None}
        if not multi_green or len(values) < 2:
            continue
        ranks = ordered(values, m)
        best[m] = [k for k, rank in ranks.items() if rank == 1]
        if m == primary:
            for record in summary:
                record['rank'] = ranks.get(record['strategy'])
    summary.sort(key=lambda r: r['rank'] or len(summary)+1)
    return summary, best


def ranking_text(info):
    primary = info['primary']
    metric = '完成率' if primary == 'completion' else primary.upper()
    winners = info['best_by_metric'][primary]
    if not info['scene']['multi_green']:
        return '路网首套信号方案未发现可切换的多种放行状态，本次不排名。'
    if not winners:
        return f'本次可比较{metric}的策略不足两种，无法排名。'
    names = '、'.join(info['labels'][k] for k in winners)
    if len(names) > 70:
        names = f'{len(winners)} 种策略'
    return f'本次按{metric}比较，{names}{"并列" if len(winners) > 1 else ""}最优。'
