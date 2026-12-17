"""Contracts shared by the two demand flows and their registered, trusted skills."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictInt, StrictFloat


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


class DemandEdit(DemandParameters):
    operation: Literal['add_vehicles','append_od','scale_global','scale_local',
                       'redistribute_vehicle_mix','reroute']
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
