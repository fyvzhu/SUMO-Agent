from dataclasses import asdict
from backend.domain.state import DialogueState
from backend.task.flow.flows import FlowsList
from backend.task.action.runner import ActionRunner, ActionCall
from backend.domain.messages import BotMessage
from backend.task.flow.steps import StartedFlowStep, CollectedFlowStep, ActionFlowStep, EndFlowStep
from backend.task.flow.links import FlowStepStaticLink, FlowStepConditionalLink, FlowStepFallbackLink
from backend.domain.contexts import (CollectedSystemContext, StartedSystemContext,
                                     InterruptedSystemContext, ResumedSystemContext)
from backend.task.flow.output import add_output_guidance
from backend.task.flow.conditions import evaluate_condition
from backend.task.action.base import ActionResult


class FlowExecutor:
    MAX_STEPS = 128
    def __init__(self, policies=None):
        from backend.task.flow.policies import default_policies
        self.policies = policies if policies is not None else default_policies()

    async def run_task(self, state: DialogueState, flows: FlowsList, action_runner: ActionRunner):
        messages = []
        for _ in range(self.MAX_STEPS):
            call = self._advance_until_action(state, flows)
            current = state.current_active_task()
            flow = flows.get_flow_by_id(current.flow_id) if current else None
            step = flow.get_step_by_id(current.step_id) if flow and current else None
            if call.action_name == 'action_listen':
                if step is not None:
                    self._advance_next_step(state, step)
                break
            if hasattr(action_runner, 'registry'):
                action_runner.registry.get(call.action_name)
            result = await action_runner.run(call, state)
            if (not isinstance(result, ActionResult) or not isinstance(result.slot_updates, dict)
                    or not isinstance(result.messages, list) or any(not isinstance(msg, BotMessage) for msg in result.messages)):
                raise ValueError('Invalid action result')
            if set(result.slot_updates) - set(flow.output_slots if flow else []):
                raise ValueError('Action returned unknown slot updates')
            for msg in result.messages:
                if msg.object is not None and msg.object.type not in {'network', 'job'}:
                    raise ValueError('Action returned unsupported object')
            if result.slot_updates:
                policy = self.policies.get(flow)
                if policy and state.active_task:
                    policy.on_output_updates(state)
                state.set_slots(result.slot_updates)
            if isinstance(current, (StartedSystemContext, InterruptedSystemContext, ResumedSystemContext)) and state.active_task:
                target = flows.get_flow_by_id(state.active_task.flow_id)
                if target is not None and target.supports_output_dir:
                    add_output_guidance(state.active_task, result.messages)
            messages.extend(result.messages)
            if state.current_active_task() is current and isinstance(step, ActionFlowStep):
                self._advance_next_step(state, step)
        else:
            raise RuntimeError('Flow step limit exceeded')
        return messages

    def _advance_until_action(self, state, flows):
        for _ in range(self.MAX_STEPS):
            current = state.current_active_task()
            if current is None:
                if not state.resumed_active_task():
                    return ActionCall(action_name='action_listen')
                from backend.domain.contexts import ResumedSystemContext
                from backend.infrastructure.logging import logger
                resumed=flows.get_flow_by_id(state.active_task.flow_id)
                if resumed is None:
                    raise ValueError('Paused flow is no longer registered')
                policy=self.policies.get(resumed)
                if policy and hasattr(policy,'on_resume'):
                    policy.on_resume(state,resumed)
                system=flows.get_flow_by_id('system_task_resumed')
                logger.info('Paused flow resumed flow={} session_id={}',resumed.id,state.current_session_id)
                state.start_active_system_task(ResumedSystemContext(flow_id=system.id,step_id=system.start_step().id,
                    resumed_flow_id=resumed.id,resumed_flow_name=resumed.name or resumed.id))
                continue
            flow = flows.get_flow_by_id(current.flow_id)
            if flow is None:
                raise ValueError(f'Unknown flow {current.flow_id}')
            step = flow.get_step_by_id(current.step_id)
            if step is None:
                raise ValueError(f'Unknown step {current.step_id}')
            call = self._run_step(state, step, flows)
            if call is not None:
                return call
        raise RuntimeError('Flow step limit exceeded')

    def _run_step(self, state, step, flows):
        if isinstance(step, StartedFlowStep):
            self._advance_next_step(state, step)
        elif isinstance(step, CollectedFlowStep):
            return self._run_collect_slots_step(step, state, flows)
        elif isinstance(step, EndFlowStep):
            if state.active_system_task:
                state.end_active_system_task()
            else:
                state.end_active_task()
        elif isinstance(step, ActionFlowStep):
            args = step.args
            if isinstance(args, str):
                if args != 'context.response' or not state.active_system_task:
                    raise ValueError('Invalid action args reference')
                args = state.active_system_task.response
            return ActionCall(action_name=step.action, action_kwargs=args)
        else:
            raise ValueError(f'Unsupported flow step {step!r}')

    def _advance_next_step(self, state, step):
        target = self._select_next_step(step, state)
        if target is None:
            raise ValueError(f'Step {step.id} has no matching next link')
        state.current_active_task().step_id = target

    def _select_next_step(self, step, state):
        for link in step.next:
            if isinstance(link, FlowStepStaticLink):
                return link.target
            if isinstance(link, FlowStepConditionalLink) and self._eval_condition(state, link.condition):
                return link.target
            if isinstance(link, FlowStepFallbackLink):
                return link.target
        return None

    def _eval_condition(self, state, condition):
        current = state.current_active_task()
        return evaluate_condition(condition, slots=state.active_task.slots if state.active_task else {},
                                  context=asdict(current) if current else {})

    def _run_collect_slots_step(self, step, state, flows):
        slots = state.active_task.slots
        if step.slot_name in slots and slots[step.slot_name] is not None and slots[step.slot_name] != '':
            if step.validate and not self._eval_condition(state, step.validate.condition):
                state.remove_slot(step.slot_name)
                response = step.validate.failure_response
                return ActionCall(action_name='action_response', action_kwargs=asdict(response) if response else {'text': '参数无效，请重新提供。'})
            self._advance_next_step(state, step)
            return None
        system_flow = flows.get_flow_by_id('system_collect_information')
        if system_flow is None or system_flow.start_step() is None:
            raise ValueError('system_collect_information flow is required')
        state.start_active_system_task(CollectedSystemContext(
            flow_id=system_flow.id, step_id=system_flow.start_step().id,
            slot_name=step.slot_name, response=asdict(step.response)))
        return None
