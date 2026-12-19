"""Public visual requests never accept filesystem paths or executable patches."""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field


class VisualizationRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operation:Literal['network','edges','junctions','connections','edit_target','diff','traffic_routes']='network'
    demand_id:str|None=Field(default=None,min_length=1,max_length=128)
    edge_ids:list[str]=Field(default_factory=list,max_length=100000)
    lane_ids:list[str]=Field(default_factory=list,max_length=100000)
    junction_ids:list[str]=Field(default_factory=list,max_length=100000)
    other_network_id:str|None=Field(default=None,max_length=128)
    expected_source_sha256:str|None=Field(default=None,pattern=r'^[0-9a-f]{64}$')
    task_id:str|None=Field(default=None,max_length=128)
    plan_fingerprint:str|None=Field(default=None,pattern=r'^[0-9a-f]{64}$')


class VisualizationParameters(VisualizationRequest):
    target_bbox: list[float] | None = None
    source_file:str
    osm_file:str|None=None
    other_file:str|None=None
    background_file:str|None=None
    name_overlay:dict=Field(default_factory=dict)
