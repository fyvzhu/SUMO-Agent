"""Read-only query input; filesystem paths are supplied only by trusted callers."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    operation: Literal['summary', 'search_roads', 'road_details', 'search_junctions',
                       'lane_details', 'connections', 'compare', 'validate','visualize'] = 'summary'
    road_name: str | None = None
    edge_ids: list[str] = Field(default_factory=list)
    lane_ids: list[str] = Field(default_factory=list)
    junction_id: str | None = None
    road_names: list[str] = Field(default_factory=list)
    center_lon: StrictFloat | None = Field(default=None, ge=-180, le=180)
    center_lat: StrictFloat | None = Field(default=None, gt=-90, lt=90)
    radius_m: StrictFloat | None = Field(default=None, gt=0)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    other_network_id: str | None = None


class QueryParameters(QueryRequest):
    source_file: str
    osm_file: str | None = None
    other_file: str | None = None
    name_overlay: dict = Field(default_factory=dict)
