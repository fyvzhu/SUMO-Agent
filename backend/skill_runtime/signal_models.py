from typing import Literal, Annotated
from pydantic import Field, field_validator, model_validator

from .demand_models import DemandSources
from backend.infrastructure.sumo.signals.controllers import controllers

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
    strategies: list[str]
    seeds: list[Annotated[int, Field(ge=0,le=2147483647)]] = Field(default_factory=lambda:[42,52,62,72,82],min_length=1)
    baseline: str | None = None
    primary: Literal['att','awt','aql','completion'] = 'att'

    @field_validator('strategies')
    @classmethod
    def select(cls, values):
        return controllers(values)

    @model_validator(mode='after')
    def comparison(self):
        if not self.baseline:
            self.baseline = 'fixed_time' if 'fixed_time' in self.strategies else self.strategies[0]
        if self.baseline not in self.strategies:
            raise ValueError('基准必须是选中的策略之一')
        if len(set(self.seeds)) != len(self.seeds):
            raise ValueError('随机种子不可重复')
        return self
