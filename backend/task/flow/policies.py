"""Opt-in domain policies. Generic flows need no policy and use declared slots."""
from dataclasses import dataclass, field


@dataclass
class FlowPolicies:
    policies: dict = field(default_factory=dict)

    def register(self, name, policy):
        if name in self.policies:
            raise ValueError(f'Duplicate flow policy: {name}')
        self.policies[name] = policy

    def get(self, flow):
        if flow is None or flow.policy is None:
            return None
        if flow.policy not in self.policies:
            raise ValueError(f'Unregistered flow policy: {flow.policy}')
        return self.policies[flow.policy]

    def validate_updates(self, flow, state, updates):
        if set(updates) - {slot.name for slot in flow.slots}:
            raise ValueError('Unknown input slot')
        policy = self.get(flow)
        if policy:
            return policy.validate_updates(state, updates)
        return dict(updates)

    def handles_turn(self, flow, state):
        policy = self.get(flow)
        return bool(policy and hasattr(policy,'handles_turn') and policy.handles_turn(state))


def default_policies():
    from backend.task.flow.network_policy import NetworkPolicy
    registry = FlowPolicies()
    registry.register('real_network', NetworkPolicy())
    from backend.task.flow.operations_policy import OperationsPolicy
    registry.register('network_operations', OperationsPolicy())
    from backend.task.flow.traffic_policy import TrafficPolicy
    registry.register('traffic',TrafficPolicy())
    from .demand_policy import DemandPolicy
    registry.register('demand', DemandPolicy())
    return registry
