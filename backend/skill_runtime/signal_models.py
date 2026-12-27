from typing import Literal
from pydantic import Field, field_validator, model_validator

from .demand_models import DemandSources
from backend.infrastructure.sumo.signals.controllers import AlgorithmId, SEEDS

EXPERIMENT = 'signal_control_impact_analysis'
PREVIEW = 'simulation_visualization'


class Scenario(DemandSources):
    stops_id: str | None = None
    stops_file: str | None = None
    poly_file: str | None = None
    begin: int = Field(default=0,ge=0)
    end: int = Field(default=3600,gt=0)

    @model_validator(mode='after')
    def window(self):
        if self.end <= self.begin:
            raise ValueError('结束时间应晚于开始时间')
        return self


class Preview(Scenario):
    display_mode: Literal['standard','real_world']


class Experiment(Scenario):
    objective: str = Field(default='',max_length=500)
    strategies: list[AlgorithmId] = Field(min_length=2)
    seeds: list[int] = Field(default_factory=lambda: list(SEEDS))
    baseline: AlgorithmId | None = None
    primary: Literal['att','awt','aql','completion'] = 'att'

    @field_validator('strategies')
    @classmethod
    def select(cls, values):
        if len(set(values)) != len(values):
            raise ValueError('请选择至少两种不同策略')
        return values

    @field_validator('seeds')
    @classmethod
    def check_seeds(cls, values):
        if values != list(SEEDS):
            raise ValueError(f'每种策略只运行一次，随机种子固定为 {SEEDS[0]}。')
        return values

    @model_validator(mode='after')
    def comparison(self):
        if not self.baseline:
            self.baseline = 'fixed_time' if 'fixed_time' in self.strategies else self.strategies[0]
        if self.baseline not in self.strategies:
            raise ValueError('基准必须是选中的策略之一')
        return self
