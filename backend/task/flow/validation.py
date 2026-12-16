"""Validate configured graphs before accepting dialogue traffic."""
from dataclasses import asdict
from backend.task.flow.conditions import parse_condition
from backend.task.flow.steps import StartedFlowStep, EndFlowStep, ActionFlowStep, CollectedFlowStep
from backend.task.flow.links import FlowStepConditionalLink

def validate_graphs(flows, action_names=None):
    if action_names is None:
        from backend.task.action.builder import build_action_runner
        action_names = build_action_runner().registry.names
    ids = [flow.id for flow in flows.flows]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate flow ids')
    for flow in flows.flows:
        if type(flow.supports_output_dir) is not bool:
            raise ValueError(f'{flow.id}: supports_output_dir must be a boolean')
        if flow.supports_output_dir and 'output_dir' not in {slot.name for slot in flow.slots}:
            raise ValueError(f'{flow.id}: output directory capability requires the output_dir input slot')
        if not isinstance(flow.resources,dict) or not all(isinstance(k,str) and k and isinstance(v,str) and v for k,v in flow.resources.items()):
            raise ValueError(f'{flow.id}: resources must map role names to resource types')
        steps = {step.id: step for step in flow.steps}
        starts = [step for step in flow.steps if isinstance(step, StartedFlowStep)]
        if len(steps) != len(flow.steps) or len(starts) != 1:
            raise ValueError(f'{flow.id}: duplicate steps or invalid start count')
        if not any(isinstance(step, EndFlowStep) for step in flow.steps):
            raise ValueError(f'{flow.id}: end step required')
        for step in flow.steps:
            if isinstance(step, EndFlowStep):
                if step.next:
                    raise ValueError(f'{flow.id}/{step.id}: end cannot have next links')
                continue
            if not step.next:
                raise ValueError(f'{flow.id}/{step.id}: next link required')
            for index, link in enumerate(step.next):
                if link.target not in steps:
                    raise ValueError(f'{flow.id}/{step.id}: unknown target {link.target}')
                if isinstance(link, FlowStepConditionalLink):
                    parse_condition(link.condition)
                elif index != len(step.next) - 1:
                    raise ValueError('Unconditional link must be last')
            if isinstance(step, CollectedFlowStep):
                if step.resource_role and step.resource_role not in flow.resources:
                    raise ValueError(f'{flow.id}/{step.id}: undeclared resource role')
                if not isinstance(step.choices,dict) or step.choices and step.resource_role:
                    raise ValueError(f'{flow.id}/{step.id}: invalid choice specification')
                if step.slot_name not in flows.slots:
                    raise ValueError(f'Unknown collect slot: {step.slot_name}')
                validate_response(asdict(step.response))
                if step.validate:
                    parse_condition(step.validate.condition)
                    if step.validate.failure_response:
                        validate_response(asdict(step.validate.failure_response))
            if isinstance(step, ActionFlowStep):
                if step.action not in action_names:
                    raise ValueError(f'Unknown action: {step.action}')
                if isinstance(step.args, str):
                    if step.args != 'context.response' or flow.id != 'system_collect_information':
                        raise ValueError('Invalid args reference')
                elif not isinstance(step.args, dict):
                    raise ValueError('Action args must be an object')
                elif step.action == 'action_response':
                    validate_response(step.args)
        reachable = set()
        pending = [starts[0].id]
        while pending:
            step_id = pending.pop()
            if step_id in reachable:
                continue
            reachable.add(step_id)
            pending.extend(link.target for link in steps[step_id].next)
        if reachable != set(steps):
            raise ValueError(f'{flow.id}: unreachable steps')
        can_end = {step.id for step in flow.steps if isinstance(step, EndFlowStep)}
        while True:
            updated = can_end | {step.id for step in flow.steps if any(link.target in can_end for link in step.next)}
            if updated == can_end:
                break
            can_end = updated
        if can_end != set(steps):
            raise ValueError(f'{flow.id}: steps without a path to end')


def validate_response(data):
    if set(data) - {'text', 'mode', 'prompt'}:
        raise ValueError('Unknown response fields (use mode, not model)')
    if not isinstance(data.get('text'), str) or data.get('mode', 'static') not in {'static', 'rephrase', 'prompt'}:
        raise ValueError('Invalid response definition')
    if data.get('mode', 'static') != 'static' and not isinstance(data.get('prompt'), str):
        raise ValueError('Prompt required for generated response')
