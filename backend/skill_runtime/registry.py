"""Explicit skill registration: manifests cannot import or execute arbitrary code."""
from dataclasses import dataclass
from typing import Callable
from functools import cache, cached_property
from types import MappingProxyType
from .signal_models import EXPERIMENT, PREVIEW, Experiment, Preview
from .models import RealNetworkParameters, SimplifiedNetworkParameters
from .traffic_models import METHOD_LABELS, TRAFFIC_SKILL, TrafficParameters


@dataclass(frozen=True)
class SkillSpec:
    name: str
    version: str
    parameter_model: type
    execute: Callable
    read_only: bool = False
    task_kind: str | None = None
    job_key: tuple[str, str | None] | None = None


@dataclass(frozen=True)
class GuideSpec:
    """Registered instructions with no callable entry point."""
    name: str
    purpose: str
    version: str = "1.0.0"


GUIDES = {
    "metrics-visualization-skill": "guidance",
    "simulation-run-skill": "guidance",
    "simulation-analysis-skill": "guidance",
    "simulation-report-skill": "guidance",
    "task-orchestration-skill": "orchestration",
    "file-analysis-skill": "guidance",
}


# Stable task identity used by both real and grid networks in stored sessions.
NETWORK = "real_network_generation"


@dataclass(frozen=True)
class TaskSpec:
    id: str
    selector: str
    input_slots: tuple[str, ...]
    resources: dict
    rules: object
    check: type
    execute: type
    produces: str | None = None

    @property
    def supports_output_dir(self):
        return self.produces is not None


class SkillRegistry:
    def __init__(self):
        self._specs = {}
        self._jobs = {}

    def register(self, spec: SkillSpec | GuideSpec):
        if isinstance(self._specs, MappingProxyType):
            raise RuntimeError('The default registry is immutable')
        if spec.name in self._specs:
            raise ValueError(f'Duplicate skill: {spec.name}')
        if isinstance(spec, SkillSpec) and spec.job_key is not None:
            if spec.read_only or not spec.task_kind or spec.job_key in self._jobs:
                raise ValueError(f'Invalid or duplicate job routing: {spec.name}')
            self._jobs[spec.job_key] = spec
        self._specs[spec.name] = spec
        self.__dict__.pop('selectable', None)
        self.__dict__.pop('tasks', None)

    @cached_property
    def selectable(self):
        return MappingProxyType({
            s.name: s.task_kind for s in self._specs.values()
            if isinstance(s, SkillSpec) and s.task_kind
        })

    def for_job(self, network_type, method=None):
        if network_type == 'traffic' and method != 'edit' and method not in METHOD_LABELS:
            raise ValueError(f'Unsupported traffic method: {method}')
        key = (network_type, 'edit' if network_type == 'traffic' and method == 'edit' else None)
        if key not in self._jobs:
            raise ValueError(f'Unsupported job: {key}')
        return self._jobs[key]

    def for_query(self, kind):
        spec, = (s for s in self._specs.values() if isinstance(s, SkillSpec)
                 and s.task_kind == kind and s.read_only)
        return spec

    @cached_property
    def tasks(self):
        # Only interactive sessions need the handlers. Standalone Skills do not load the Agent.
        specs = {}
        for task in _task_specs():
            if task.id in specs or task.selector not in task.input_slots:
                raise ValueError(f'Invalid or duplicate task: {task.id}')
            specs[task.id] = task
        if set(specs) != set(self.selectable.values()):
            raise ValueError('Task definitions do not match the registered Skills')
        for name, kind in self.selectable.items():
            skill = self.get(name)
            writes = specs[kind].supports_output_dir
            if skill.read_only == writes or bool(skill.job_key) != writes:
                raise ValueError(f'Inconsistent execution mode: {name}')
        return MappingProxyType(specs)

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


@cache
def default_registry():
    registry = SkillRegistry()
    for name, purpose in GUIDES.items():
        registry.register(GuideSpec(name, purpose))
    registry.register(SkillSpec('real-network-generation-skill', '1.0.0',
        RealNetworkParameters, _real_network,
        task_kind=NETWORK, job_key=('real', None)))
    registry.register(SkillSpec('simplified-network-generation-skill', '1.0.0',
        SimplifiedNetworkParameters, _simplified_network,
        task_kind=NETWORK, job_key=('simplified', None)))
    from .query_models import QueryParameters
    from .edit_models import EditParameters
    registry.register(SkillSpec('network-query-skill', '1.0.0',
                               QueryParameters, _query_network, read_only=True, task_kind='network_query'))
    registry.register(SkillSpec('network-edit-skill', '1.0.0',
                               EditParameters, _edit_network, task_kind='network_edit', job_key=('edited', None)))
    from .visualization_models import VisualizationParameters
    from backend.infrastructure.sumo.network_visualization import visualization_skill
    registry.register(SkillSpec('map-visualization-skill', '1.0.0',
                               VisualizationParameters, visualization_skill, read_only=True))
    from backend.infrastructure.sumo.traffic_generation import generate_traffic
    registry.register(SkillSpec(TRAFFIC_SKILL, '1.0.0', TrafficParameters, generate_traffic,
                                task_kind='traffic_generation', job_key=('traffic', None)))
    from .demand_models import DemandQuery, DemandEdit
    from backend.infrastructure.sumo.demand_skills import query_skill, edit_skill
    registry.register(SkillSpec('traffic-query-skill', '2.0.0',
                                DemandQuery, query_skill, read_only=True, task_kind='traffic_query'))
    registry.register(SkillSpec('traffic-edit-skill', '2.0.0',
                                DemandEdit, edit_skill, task_kind='traffic_edit', job_key=('traffic', 'edit')))
    from backend.infrastructure.sumo.signals.experiment import experiment, preview
    registry.register(SkillSpec('signal-control-skill','1.0.0',Experiment,experiment,
                                task_kind=EXPERIMENT,job_key=('experiment',None)))
    registry.register(SkillSpec('simulation-visualization-skill','1.0.0',Preview,preview,
                                read_only=True,task_kind=PREVIEW))
    registry._specs = MappingProxyType(registry._specs)
    registry._jobs = MappingProxyType(registry._jobs)
    return registry


async def _query_network(parameters, output_dir, runtime, version, progress, **options):
    from backend.infrastructure.sumo.query_execution import query_skill
    return await query_skill(parameters, output_dir, runtime, version, progress, **options)


async def _edit_network(parameters, output_dir, runtime, version, progress, **options):
    from backend.infrastructure.sumo.network_edit import edit_network
    return await edit_network(parameters, output_dir, runtime, version, progress, **options)

def task_spec(kind):
    return default_registry().tasks[kind]


def _task_specs():
    from backend.agent.tools.network_generation import PrepareNetworkGeneration, SubmitNetworkGeneration
    from backend.agent.tools.network_tasks import PrepareNetworkOperation, ExecuteNetworkQuery, SubmitNetworkEdit
    from backend.agent.tools.traffic_operations import PrepareDemand, ExecuteDemandQuery, SubmitDemandEdit
    from backend.agent.tools.traffic_generation import PrepareTraffic, SubmitTraffic
    from backend.domain.network_parameters import PARAMETER_FIELDS
    from .traffic_models import ROLES
    from backend.domain.network_policy import NetworkPolicy
    from backend.domain.operations_policy import OperationsPolicy
    from backend.domain.traffic_policy import TrafficPolicy
    from backend.domain.demand_policy import DemandPolicy
    from backend.agent.tools.signals import PrepareScenario, RunScenario

    for kind, fields in [(EXPERIMENT, ('strategies','baseline','primary','seeds','output_dir')),
                         (PREVIEW, ('display_mode',))]:
        yield TaskSpec(kind,'simulation_action',
            ('simulation_action','network_id','network_reference','demand_id','demand_reference',
             'upload_role','begin','end',*fields),
            {'source_network':'network','source_demand':'demand','stops':'stops'},
            DemandPolicy(),PrepareScenario,RunScenario,'experiment' if kind==EXPERIMENT else None)

    yield TaskSpec(
        id=NETWORK, selector='network_type', input_slots=tuple(sorted(PARAMETER_FIELDS)),
        resources={
            'polygon': 'polygon', 'od_extent': 'od_extent', 'taz_extent': 'taz_extent',
        },
        rules=NetworkPolicy(), check=PrepareNetworkGeneration, execute=SubmitNetworkGeneration,
        produces='network',
    )
    yield TaskSpec(
        id='network_query', selector='query_action',
        input_slots=(
            'upload_role', 'network_id', 'network_reference', 'network_name', 'road_name',
            'edge_ids', 'lane_ids', 'junction_id', 'radius_m',
            'reference_location', 'center_lon', 'center_lat', 'query_action', 'view',
            'road_names', 'other_network_id', 'limit', 'offset',
        ),
        resources={
            'source_network': 'network', 'comparison_network': 'network',
        },
        rules=OperationsPolicy(), check=PrepareNetworkOperation, execute=ExecuteNetworkQuery,
        produces=None,
    )
    yield TaskSpec(
        id='network_edit', selector='edit_operation',
        input_slots=(
            'upload_role', 'network_id', 'network_reference', 'network_name', 'road_name',
            'edge_ids', 'lane_ids', 'junction_id', 'radius_m',
            'reference_location', 'center_lon', 'center_lat', 'output_dir', 'edit_operation',
            'speed_kmh', 'num_lanes', 'new_lane_turn', 'allow', 'disallow', 'permission_mode', 'keep_edge_ids',
            'crop_edge_ids', 'crop_bbox', 'connections_json', 'new_edge_json', 'scope_all',
        ),
        resources={
            'source_network': 'network',
        },
        rules=OperationsPolicy(), check=PrepareNetworkOperation, execute=SubmitNetworkEdit,
        produces='network',
    )
    yield TaskSpec(
        id='traffic_generation', selector='method',
        input_slots=(
            'output_dir', 'upload_role', 'method', 'network_id', 'traffic_level', 'begin',
            'end', 'vehicle_count', 'rate_vph', 'arrival_process', 'vehicle_class', 'seed',
            'origin', 'destination', 'via_edge_ids', 'inputs', 'crs', 'time_origin', 'engine',
            'max_snap_distance_m', 'gps_fill_gaps_m', 'scale', 'network_reference',
        ),
        resources={
            'source_network': 'network',
            **{role: 'demand' if role == 'route_pool' else role for role in sorted(ROLES)},
        },
        rules=TrafficPolicy(), check=PrepareTraffic, execute=SubmitTraffic,
        produces='demand',
    )
    yield TaskSpec(
        id='traffic_query', selector='traffic_query_action',
        input_slots=(
            'network_id', 'network_reference', 'demand_id', 'demand_reference', 'upload_role',
            'traffic_query_action', 'interval', 'vehicle_id', 'road_name',
            'junction_id', 'approach',
        ),
        resources={
            'source_network': 'network', 'source_demand': 'demand',
        },
        rules=DemandPolicy(), check=PrepareDemand, execute=ExecuteDemandQuery,
        produces=None,
    )
    yield TaskSpec(
        id='traffic_edit', selector='traffic_edit_operation',
        input_slots=(
            'network_id', 'network_reference', 'demand_id', 'demand_reference', 'upload_role',
            'traffic_edit_operation', 'direction', 'vehicle_count',
            'vehicle_class', 'origin', 'destination', 'begin', 'end', 'road_name', 'factor',
            'percentage', 'vehicle_mix', 'output_dir',
        ),
        resources={
            'source_network': 'network', 'source_demand': 'demand',
        },
        rules=DemandPolicy(), check=PrepareDemand, execute=SubmitDemandEdit,
        produces='demand',
    )
