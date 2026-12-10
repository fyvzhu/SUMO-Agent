"""Explicit skill registration: manifests cannot import or execute arbitrary code."""
from dataclasses import dataclass
from typing import Callable
from .models import RealNetworkParameters


@dataclass(frozen=True)
class SkillSpec:
    name: str
    version: str
    entrypoint: str
    parameter_model: type
    execute: Callable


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


async def _real_network(parameters, output_dir, runtime, version, progress):
    from backend.infrastructure.sumo.real_network import generate_real_network
    return await generate_real_network(parameters, output_dir, runtime.netconvert_binary,
        runtime.sumo_home, runtime.http_timeout_seconds, runtime.user_agent, version, progress)


def default_registry():
    registry = SkillRegistry()
    registry.register(SkillSpec('real-network-generation-skill', '1.0.0',
        'builtin:real-network-generation-skill', RealNetworkParameters, _real_network))
    return registry
