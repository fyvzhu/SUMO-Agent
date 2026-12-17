"""Explicit skill registration: manifests cannot import or execute arbitrary code."""
from dataclasses import dataclass
from typing import Callable
from .models import RealNetworkParameters, SimplifiedNetworkParameters


@dataclass(frozen=True)
class SkillSpec:
    name: str
    version: str
    entrypoint: str
    parameter_model: type
    execute: Callable
    read_only: bool = False


class SkillRegistry:
    def __init__(self):
        self._specs = {}

    def register(self, spec: SkillSpec):
        if spec.name in self._specs:
            raise ValueError(f'Duplicate skill: {spec.name}')
        self._specs[spec.name] = spec

    def get(self, name):
        if name not in self._specs:
            raise ValueError(f'未注册的技能：{name}')
        return self._specs[name]


async def _real_network(parameters, output_dir, runtime, version, progress, **output_options):
    from backend.infrastructure.sumo.real_network import generate_real_network
    return await generate_real_network(parameters, output_dir, runtime.netconvert_binary,
        runtime.sumo_home, runtime.http_timeout_seconds, runtime.user_agent, version, progress,
        **output_options)


async def _simplified_network(parameters, output_dir, runtime, version, progress, **output_options):
    from backend.infrastructure.sumo.simplified_network import generate_simplified_network
    return await generate_simplified_network(parameters, output_dir, runtime.netgenerate_binary,
        runtime.sumo_home, version, progress, **output_options)


def default_registry():
    registry = SkillRegistry()
    registry.register(SkillSpec('real-network-generation-skill', '1.0.0',
        'builtin:real-network-generation-skill', RealNetworkParameters, _real_network))
    registry.register(SkillSpec('simplified-network-generation-skill', '1.0.0',
        'builtin:simplified-network-generation-skill', SimplifiedNetworkParameters, _simplified_network))
    from .query_models import QueryParameters
    from .edit_models import EditParameters
    registry.register(SkillSpec('network-query-skill', '1.0.0', 'builtin:network-query-skill',
                               QueryParameters, _query_network, read_only=True))
    registry.register(SkillSpec('network-edit-skill', '1.0.0', 'builtin:network-edit-skill',
                               EditParameters, _edit_network))
    from .visualization_models import VisualizationParameters
    from backend.infrastructure.sumo.network_visualization import visualization_skill
    registry.register(SkillSpec('network-visualization-skill','1.0.0','builtin:network-visualization-skill',
                               VisualizationParameters,visualization_skill,read_only=True))
    from .traffic_models import TRAFFIC_SKILLS,TrafficParameters
    for method,name in TRAFFIC_SKILLS.items():
        registry.register(SkillSpec(name,'1.0.0','builtin:'+name,TrafficParameters,_traffic_entry(method)))
    from .demand_models import DemandQuery, DemandEdit
    from backend.infrastructure.sumo.demand_skills import query_skill, edit_skill
    registry.register(SkillSpec('traffic-query-skill','1.0.0','builtin:traffic-query-skill',
                                DemandQuery,query_skill,read_only=True))
    registry.register(SkillSpec('traffic-edit-skill','1.0.0','builtin:traffic-edit-skill',
                                DemandEdit,edit_skill))
    return registry

def _traffic_entry(method):
    async def execute(parameters,output_dir,runtime,version,progress,**options):
        if parameters.method!=method:raise ValueError('车流方式与所调用 Skill 不一致')
        from backend.infrastructure.sumo.traffic_generation import generate_traffic
        return await generate_traffic(parameters,output_dir,runtime,version,progress,**options)
    return execute


async def _query_network(parameters, output_dir, runtime, version, progress, **options):
    from backend.infrastructure.sumo.query_execution import query_skill
    return await query_skill(parameters, output_dir, runtime, version, progress, **options)


async def _edit_network(parameters, output_dir, runtime, version, progress, **options):
    from backend.infrastructure.sumo.network_edit import edit_network
    return await edit_network(parameters, output_dir, runtime, version, progress, **options)
