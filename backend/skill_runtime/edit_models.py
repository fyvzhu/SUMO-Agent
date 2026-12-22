"""Bounded declarative inputs for edits to an immutable SUMO network."""
from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator, model_validator

# SUMO vClasses, including rail and service classes that can occur in imported nets.
VEHICLE_CLASSES = set('ignoring private emergency authority army vip passenger hov taxi bus coach delivery truck trailer motorcycle moped bicycle pedestrian tram rail_urban rail rail_electric rail_fast ship evehicle custom1 custom2 container cable_car subway aircraft wheelchair scooter drone'.split())


class ConnectionEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    from_edge: StrictStr = Field(min_length=1)
    to_edge: StrictStr = Field(min_length=1)
    from_lane: StrictInt = Field(ge=0)
    to_lane: StrictInt = Field(ge=0)
    action: Literal['add', 'delete']


class NewEdge(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    id: StrictStr = Field(min_length=1, max_length=200)
    from_junction: StrictStr = Field(min_length=1)
    to_junction: StrictStr = Field(min_length=1)
    num_lanes: StrictInt = Field(ge=1, le=100)
    speed_kmh: StrictFloat = Field(gt=0, le=1000)
    name: StrictStr = Field(min_length=1, max_length=500)
    shape: list[list[StrictFloat]] | StrictStr | None = None
    geometry: Literal['straight'] | None = None
    bidirectional: StrictBool

    @model_validator(mode='after')
    def safe_geometry(self):
        if self.id.startswith(':') or any(char.isspace() for char in self.id):
            raise ValueError('new_edge.id must be an external SUMO edge ID without whitespace')
        if self.from_junction == self.to_junction:
            raise ValueError('New edge requires distinct existing endpoints')
        if self.shape is None and self.geometry != 'straight':
            raise ValueError("Provide explicit shape or geometry='straight'")
        if self.shape is not None:
            points = ([list(map(float, item.split(','))) for item in self.shape.split()]
                      if isinstance(self.shape, str) else self.shape)
            if len(points) < 2 or any(len(p) not in (2, 3) or not all(math.isfinite(v) for v in p) for p in points):
                raise ValueError('shape requires at least two finite x,y[,z] network coordinate points')
            if len({tuple(p) for p in points}) < 2:
                raise ValueError('shape must have positive length')
        return self


class EditParameters(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    source_file: StrictStr = Field(min_length=1)
    source_sha256: StrictStr = Field(pattern=r'^[a-fA-F0-9]{64}$')
    operation: Literal['set_speed', 'delete_edges', 'set_lane_count', 'set_permissions', 'set_oneway', 'set_connections', 'crop', 'add_edge']
    network_name: StrictStr | None = Field(default=None, max_length=80)
    edge_ids: list[StrictStr] = Field(default_factory=list, max_length=100000)
    lane_ids: list[StrictStr] = Field(default_factory=list, max_length=100000)
    speed_kmh: StrictFloat | None = Field(default=None, gt=0, le=1000)
    new_lane_turn: Literal['straight','left','right'] | None = None
    num_lanes: StrictInt | None = Field(default=None, ge=1, le=100)
    permission_mode: Literal['add', 'remove', 'replace'] | None = None
    allow: list[StrictStr] | None = None
    disallow: list[StrictStr] | None = None
    keep_edge_ids: list[StrictStr] = Field(default_factory=list, max_length=100000)
    connections: list[ConnectionEdit] = Field(default_factory=list, max_length=100000)
    bbox: list[StrictFloat] | None = None
    crop_edge_ids: list[StrictStr] = Field(default_factory=list, max_length=100000)
    new_edge: NewEdge | None = None
    vehicle_classes: list[StrictStr] = Field(default_factory=lambda: ['passenger'])
    # Trusted worker enrichment; never a model-extracted or public Flow field.
    name_overlay: dict[str, dict] = Field(default_factory=dict)

    @field_validator('edge_ids', 'lane_ids', 'keep_edge_ids', 'crop_edge_ids')
    @classmethod
    def exact_ids(cls, value):
        if any(not item.strip() or item != item.strip() or item.startswith(':') for item in value):
            raise ValueError('IDs must be exact non-internal SUMO IDs')
        if len(set(value)) != len(value):
            raise ValueError('IDs must be unique')
        return value

    @field_validator('allow', 'disallow', 'vehicle_classes')
    @classmethod
    def valid_classes(cls, value):
        if value is not None and (not value or not set(value) <= VEHICLE_CLASSES):
            raise ValueError('Vehicle classes must be a nonempty list of supported SUMO vClasses')
        return value

    @field_validator('bbox')
    @classmethod
    def valid_bbox(cls, value):
        if value is not None and (len(value) != 4 or not all(math.isfinite(v) for v in value) or value[0] >= value[2] or value[1] >= value[3]):
            raise ValueError('bbox requires finite network coordinates [west,south,east,north]')
        return value

    @field_validator('network_name')
    @classmethod
    def safe_name(cls, value):
        if value is not None and not re.fullmatch(r'[\w-]+', value, flags=re.UNICODE):
            raise ValueError('network_name may contain letters, digits, underscores and hyphens')
        return value

    @model_validator(mode='after')
    def operation_scope(self):
        allowed = {'set_speed': {'edge_ids','lane_ids','speed_kmh'}, 'delete_edges': {'edge_ids'},
            'set_lane_count': {'edge_ids','num_lanes','new_lane_turn'}, 'set_permissions': {'edge_ids','lane_ids','allow','disallow','permission_mode'},
            'set_oneway': {'edge_ids','keep_edge_ids'}, 'set_connections': {'connections'},
            'crop': {'bbox','crop_edge_ids'}, 'add_edge': {'new_edge'}}[self.operation]
        scoped = {'new_lane_turn','edge_ids','lane_ids','speed_kmh','num_lanes','allow','disallow','permission_mode','keep_edge_ids','connections','bbox','crop_edge_ids','new_edge'}
        if any(getattr(self, k) not in (None, []) for k in scoped - allowed):
            raise ValueError(f'Parameters conflict with operation {self.operation}')
        if self.edge_ids and self.lane_ids and self.operation in ('set_speed','set_permissions'):
            raise ValueError('目标范围冲突，按道路或按车道只能选择一种，车道使用完整 Lane ID')
        if self.allow is not None and self.permission_mode in ('add','remove'):
            raise ValueError('增减禁行使用 disallow，allow 表示完整白名单')
        if self.allow is not None and self.disallow is not None:
            raise ValueError('Supply allow or disallow, not both')
        if self.bbox is not None and self.crop_edge_ids:
            raise ValueError('Supply bbox or crop_edge_ids, not both')
        if self.keep_edge_ids and not set(self.keep_edge_ids) < set(self.edge_ids):
            raise ValueError('keep_edge_ids must be a nonempty proper subset of edge_ids')
        return self

    def required_missing(self):
        operation = self.operation
        missing = []
        if operation in {'set_speed','set_permissions'} and not (self.edge_ids or self.lane_ids):
            missing.append('edge_ids_or_lane_ids')
        if operation in {'delete_edges','set_lane_count','set_oneway'} and not self.edge_ids:
            missing.append('edge_ids')
        required = {'set_speed':'speed_kmh', 'set_lane_count':'num_lanes', 'set_oneway':'keep_edge_ids',
                    'set_connections':'connections', 'add_edge':'new_edge'}.get(operation)
        if required and getattr(self, required) in (None, []):
            missing.append(required)
        if operation == 'set_permissions' and self.allow is None and self.disallow is None:
            missing.append('allow_or_disallow')
        if operation == 'crop' and self.bbox is None and not self.crop_edge_ids:
            missing.append('bbox_or_crop_edge_ids')
        return missing

    def validate_complete(self):
        if missing := self.required_missing():
            raise ValueError('Missing edit parameters: ' + ', '.join(missing))
