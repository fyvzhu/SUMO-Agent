"""Contracts shared by the two demand tasks and their registered, trusted skills."""
from typing import Literal

from backend.domain.validation import combination
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictInt, StrictFloat, model_validator


class VehicleShare(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    vehicle_class: StrictStr
    percentage: StrictInt | StrictFloat


class DemandSources(BaseModel):
    """Session-owned files and their revisions, independent of the requested operation."""
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, str_strip_whitespace=True)
    network_id: str
    demand_id: str
    source_file: str
    demand_file: str
    source_sha256: str = Field(pattern='^[0-9a-f]{64}$')
    demand_sha256: str = Field(pattern='^[0-9a-f]{64}$')


class DemandParameters(DemandSources):
    road: str | None = None

    def options(self):
        return self.model_dump(exclude_none=True, exclude=set(DemandSources.model_fields))


class DemandQuery(DemandParameters):
    operation: Literal['vehicle_total','vehicle_types','time_distribution','od_distribution',
                       'edge_usage','vehicle_route','turn_ratio']
    vehicle_id: str | None = None
    junction_id: str | None = None
    approach: str | None = None
    interval: float | None = Field(default=None, gt=0)


ADJUST_FIELDS = {
    'adjust_vehicles': ('direction', 'vehicle_count'),
    'adjust_od': ('direction', 'origin', 'destination', 'vehicle_count', 'begin', 'end', 'vehicle_class'),
}


class DemandEdit(DemandParameters):
    route_plan_sha256: str | None = Field(default=None, pattern='^[0-9a-f]{64}$')
    operation: Literal['adjust_vehicles','adjust_od','scale_global','scale_local',
                       'redistribute_vehicle_mix','reroute']
    direction: Literal['increase', 'decrease'] | None = None
    count: int | None = Field(default=None, gt=0)
    vehicle_class: str | None = None
    origin: str | None = None
    destination: str | None = None
    begin: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)
    factor: float | None = Field(default=None, gt=0)
    percentage: float | None = Field(default=None, gt=0, le=100)
    vehicle_mix: list[VehicleShare] | None = None
    seed: int = 42

    @model_validator(mode='after')
    def validate_adjustment(self):
        fields = ADJUST_FIELDS.get(self.operation)
        if fields:
            for field in fields:
                if getattr(self, 'count' if field == 'vehicle_count' else field) in (None, ''):
                    raise ValueError(f'缺少增减车辆参数 {field}')
            if self.operation == 'adjust_vehicles' and any(
                v is not None for v in (self.origin, self.destination, self.begin, self.end)
            ):
                raise ValueError('指定起终点或时段时请使用指定 OD 增减。')
            if self.direction == 'increase' and self.vehicle_class == 'all':
                raise combination('increase_class', ['vehicle_class', 'direction'], '请指定新增车型。')
            if self.operation == 'adjust_od' and self.begin >= self.end:
                raise combination('invalid_window', ['begin', 'end'], '结束发车时间须晚于开始发车时间。')
        return self
