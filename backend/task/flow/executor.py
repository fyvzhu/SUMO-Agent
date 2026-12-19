from dataclasses import asdict
from backend.domain.state import DialogueState
from backend.task.flow.flows import FlowsList
from backend.task.action.runner import ActionRunner, ActionCall
from backend.domain.messages import BotMessage
from backend.task.flow.steps import StartedFlowStep, CollectedFlowStep, ActionFlowStep, EndFlowStep
from backend.task.flow.links import FlowStepStaticLink, FlowStepConditionalLink, FlowStepFallbackLink
from backend.domain.contexts import CollectedSystemContext
from backend.task.flow.steps import WaitStep, FlowStepType
from backend.task.flow.confirmation import prepare_confirmation, invalidate_confirmation
from backend.task.flow.interaction import ask, render, choice_items
from backend.task.flow.lifecycle import restore, link_dependency
from backend.simulation.output_paths import OutputDirectoryError
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import field_name
from backend.task.flow.conditions import evaluate_condition
from backend.task.action.base import ActionResult


class FlowExecutor:
    MAX_STEPS = 128

    def __init__(self, policies=None, *, agent=None):
        self.agent = agent
        from backend.task.flow.policies import default_policies

        self.policies = policies if policies is not None else default_policies()

    async def run_task(self, state: DialogueState, flows: FlowsList, action_runner: ActionRunner):
        messages = []
        for _ in range(self.MAX_STEPS):
            call = self._advance_until_action(state, flows)
            current = state.current_active_task()
            flow = flows.get_flow_by_id(current.flow_id) if current else None
            step = flow.get_step_by_id(current.step_id) if flow and current else None
            if call.action_name == 'await_input':
                state.active_task.interaction['step_id'] = state.active_task.step_id
                if self.agent:
                    messages.extend(await self.agent.respond(state))
                messages.append(render(state))
                break
            if call.action_name == 'action_listen':
                if step is not None:
                    self._advance_next_step(state, step)
                break
            if hasattr(action_runner, 'registry'):
                action_runner.registry.get(call.action_name)
            try:
                result = await action_runner.run(call, state)
            except OutputDirectoryError as exc:
                logger.warning('[输出目录] 指定位置不可用，需重新选择，原因 {}', exc)
                invalidate_confirmation(current)
                current.step_id = flow.start_step().id
                messages.append(BotMessage(text=f'指定的输出目录无法使用：{exc}。请发送新的文件夹路径或回复“使用默认目录”，然后重新确认。'))
                continue
            except ValueError as exc:
                if not current or not getattr(current, 'confirmed_fingerprint', None):
                    raise
                logger.warning('[任务提交] 提交前校验失败，需重新核对参数，原因 {}', exc)
                invalidate_confirmation(current)
                current.step_id = flow.start_step().id
                messages.append(BotMessage(text='源文件或任务参数已变化，本次未提交。请重新核对。'))
                continue
            if (
                not isinstance(result, ActionResult)
                or not isinstance(result.slot_updates, dict)
                or not isinstance(result.messages, list)
                or any(not isinstance(msg, BotMessage) for msg in result.messages)
            ):
                raise ValueError('Invalid action result')
            if set(result.slot_updates) - set(flow.output_slots if flow else []):
                raise ValueError('Action returned unknown slot updates')
            for msg in result.messages:
                if msg.object is not None and msg.object.type not in {'network', 'job'}:
                    raise ValueError('Action returned unsupported object')
            if result.slot_updates:
                if state.active_task:
                    invalidate_confirmation(state.active_task)
                state.set_slots(result.slot_updates)
            if isinstance(current, CollectedSystemContext) and result.messages and state.active_task:
                message = result.messages[-1]
                ask(state.active_task, message.text, slot=current.slot_name,
                    questions={current.slot_name: message.text})
                if self.agent:
                    messages.extend(await self.agent.respond(state))
                    message.text = state.active_task.interaction['text']
                message.interaction = dict(id=state.active_task.interaction['id'], kind='value')
            if not state.active_system_task and state.active_task:
                link_dependency(state, flow, result.messages, flows)
            if (self.agent and current is state.active_task and current and result.messages
                    and current.flow_id in ('network_query', 'traffic_query') and not current.interaction):
                result.messages.extend(await self.agent.respond(state, answer=result.messages[-1]))
            messages.extend(result.messages)
            if state.current_active_task() is current and isinstance(step, ActionFlowStep):
                self._advance_next_step(state, step)
        else:
            raise RuntimeError('Flow step limit exceeded')
        if state.active_task and state.active_task.interaction:
            task = state.active_task
            request = task.interaction
            flow = flows.get_flow_by_id(task.flow_id)
            title = (flow.name or flow.id) if flow else task.flow_id
            if request.get('kind') == 'confirm':
                logger.info('[任务确认] {}参数已收集，已生成摘要，等待用户确认后提交。', title)
            elif request.get('kind') != 'job':
                slot = request.get('slot') or request.get('role')
                label = field_name(slot, flows) or {
                    'choice': '所需选项', 'resource': '输入文件'}.get(request.get('kind'), '所需信息')
                if task.flow_id == 'traffic_generation' and task.slots.get('method') == 'od_pair' and slot == 'vehicle_count':
                    label = '车辆总数或小时流率'
                logger.info('[参数澄清] {}正在等待用户补充{}，当前进度已保留。', title, label)
        return messages

    def _advance_until_action(self, state, flows):
        for _ in range(self.MAX_STEPS):
            current = state.current_active_task()
            if current is None:
                if not restore(state, flows, self.policies):
                    return ActionCall(action_name='action_listen')
                from backend.domain.contexts import ResumedSystemContext

                resumed = flows.get_flow_by_id(state.active_task.flow_id)
                if resumed is None:
                    raise ValueError('Paused flow is no longer registered')
                system = flows.get_flow_by_id('system_task_resumed')

                state.start_active_system_task(
                    ResumedSystemContext(
                        flow_id=system.id,
                        step_id=system.start_step().id,
                        resumed_flow_id=resumed.id,
                        resumed_flow_name=resumed.name or resumed.id,
                    )
                )
                continue
            if current is state.active_task and current.waiting_job:
                job = current.waiting_job
                ask(
                    current,
                    '已提交前置任务，正在等待所需资源生成。完成后将继续当前任务。',
                    kind='job',
                    job_id=job['job_id'],
                )
                return ActionCall(action_name='await_input')
            flow = flows.get_flow_by_id(current.flow_id)
            if flow is None:
                raise ValueError(f'Unknown flow {current.flow_id}')
            step = flow.get_step_by_id(current.step_id)
            if step is None:
                raise ValueError(f'Unknown step {current.step_id}')
            logger.debug('流程调度 flow={} step={} type={}', flow.id, step.id, type(step).__name__)
            call = self._run_step(state, step, flows)
            if call is not None:
                return call
        raise RuntimeError('Flow step limit exceeded')

    def _run_step(self, state, step, flows):
        if isinstance(step, StartedFlowStep):
            self._advance_next_step(state, step)
        elif isinstance(step, WaitStep):
            task = state.active_task
            if step.type == FlowStepType.CONFIRM:
                if not task.confirmed_fingerprint:
                    flow = flows.get_flow_by_id(task.flow_id)
                    ask(
                        task,
                        prepare_confirmation(state, flow),
                        kind='confirm',
                        supports_output_dir=flow.supports_output_dir,
                    )
                    return ActionCall(action_name='await_input')
            elif task.interaction:
                return ActionCall(action_name='await_input')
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
        return evaluate_condition(
            condition,
            slots=state.active_task.slots if state.active_task else {},
            context=asdict(current) if current else {},
        )

    def _run_collect_slots_step(self, step, state, flows):
        slots = state.active_task.slots
        if step.slot_name in slots and slots[step.slot_name] is not None and slots[step.slot_name] != '':
            if step.validate and not self._eval_condition(state, step.validate.condition):
                state.remove_slot(step.slot_name)
                response = step.validate.failure_response
                return ActionCall(
                    action_name='action_response',
                    action_kwargs=asdict(response) if response else {'text': '参数无效，请重新提供。'},
                )
            self._advance_next_step(state, step)
            return None
        if step.resource_role or step.choices:
            task = state.active_task
            flow = flows.get_flow_by_id(task.flow_id)
            ask(
                task,
                step.response.text,
                role=step.resource_role,
                items=choice_items(step.slot_name, step.choices),
                inline=True,
                resource_type=flow.resources.get(step.resource_role),
                slot=step.slot_name,
            )
            return ActionCall(action_name='await_input')
        system_flow = flows.get_flow_by_id('system_collect_information')
        if system_flow is None or system_flow.start_step() is None:
            raise ValueError('system_collect_information flow is required')
        state.start_active_system_task(
            CollectedSystemContext(
                flow_id=system_flow.id,
                step_id=system_flow.start_step().id,
                slot_name=step.slot_name,
                response=asdict(step.response),
            )
        )
        return None
