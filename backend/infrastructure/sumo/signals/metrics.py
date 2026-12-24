"""MyLight EvaluationReport episodes. Equal weight per valid episode (ddof=0)."""
from math import isclose
from statistics import fmean, pstdev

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
    episodes: list[Episode]

    def rows(self, strategy, params):
        if [e.seed for e in self.episodes] != params.seeds:
            raise ValueError('返回的评测种子与请求不一致。')
        for episode in self.episodes:
            if episode.simulation_seconds != params.end - params.begin:
                raise ValueError('返回的仿真时长与请求不一致。')
            if not isclose(episode.completion, episode.completed_vehicles / episode.simulation_seconds):
                raise ValueError('完成率与本轮到达车辆数、仿真时长不一致。')
            row = episode.model_dump()
            if not episode.completed_vehicles:
                row['att'] = row['awt'] = row['trip_delay'] = None
            yield dict(strategy=strategy, **row)


def summarize(rows, baseline):
    metrics = [*METRICS, *(m for m in EXTRA if any(r.get(m) is not None for r in rows))]
    summary = []
    for key in dict.fromkeys(row['strategy'] for row in rows):
        group = [r for r in rows if r['strategy'] == key]
        record = dict(strategy=key, runs=len(group))
        for metric in metrics:
            values = [row[metric] for row in group if row.get(metric) is not None]
            record[metric] = fmean(values) if values else None
            record[metric+'_std'] = pstdev(values) if values else None
            record[metric+'_valid'] = len(values)
        summary.append(record)
    base = next(row for row in summary if row['strategy']==baseline)
    for row in summary:
        for m in metrics:
            a, b = row[m], base[m]
            row[m+'_delta'] = (None if a is None or b is None else
                               a-b if m=='completion' else (a-b)*100/b if b else None)
    return summary


def paired(rows, baseline):
    """Count matched outcomes independently for each core metric, ignoring missing pairs."""
    base = {r['seed']: r for r in rows if r['strategy'] == baseline}
    result = {}
    for row in rows:
        key = row['strategy']
        if key == baseline or row['seed'] not in base:
            continue
        group = result.setdefault(key, {})
        for metric in METRICS:
            counts = group.setdefault(metric, dict(better=0, tied=0, worse=0))
            a, b = row[metric], base[row['seed']][metric]
            if a is None or b is None:
                continue
            better = a > b if metric == 'completion' else a < b
            counts['tied' if a == b else 'better' if better else 'worse'] += 1
    return result
