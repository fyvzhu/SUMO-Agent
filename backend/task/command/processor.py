from backend.task.flow.lifecycle import restore
from backend.task.flow.source_selection import initial_sources
from typing import List
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import field_name

from backend.domain.contexts import TaskContext, StartedSystemContext, InterruptedSystemContext, ResumedSystemContext, \
    CanceledSystemContext
from backend.domain.state import DialogueState
from backend.task.command.models import Command, StartFlowCommand, SetSlotsCommand, ResumeFlowCommand, CancelFlowCommand
from backend.task.flow.flows import FlowsList


class CommandProcessor:
    """
    命令处理器
    """

    def __init__(self, policies=None):
        from backend.task.flow.policies import default_policies
        self.policies = policies if policies is not None else default_policies()

    def run(self,
            state: DialogueState,
            commands: List[Command],
            flow_list: FlowsList
            ) -> None:
        controls = [index for index, item in enumerate(commands)
                    if isinstance(item, (StartFlowCommand, ResumeFlowCommand, CancelFlowCommand))]
        if len(controls) > 1 or (controls and controls[0] != 0):
            raise ValueError('Flow-control command must be unique and precede slot updates')
        if controls and isinstance(commands[controls[0]], (ResumeFlowCommand, CancelFlowCommand)) and len(commands) > 1:
            raise ValueError('Resume/cancel cannot be combined with other commands')
        previous = state.active_task
        for command in commands:
            self._apply(state, command=command, flow_list=flow_list)
        task = state.active_task
        if task and commands and state.pending_turn and isinstance(commands[0], (StartFlowCommand, SetSlotsCommand)):
            from backend.plan.context_builder import user_goal

            text = user_goal(state)
            if text and (task is not previous or any(isinstance(c, SetSlotsCommand) for c in commands)):
                # Keep the original request and recent corrections across uploads and suspension.
                parts = task.objective.splitlines()
                if not parts or text != parts[-1]:
                    parts.append(text)
                task.objective = '\n'.join(parts[:1] + parts[1:][-10:])


    def _apply(self, state: DialogueState, *, command: Command, flow_list: FlowsList):

        if isinstance(command, StartFlowCommand):
            self._handle_start_flow(state, command, flow_list)  # 最复杂
        elif isinstance(command, SetSlotsCommand):
            self._handle_set_slots(state, command, flow_list)
        elif isinstance(command, ResumeFlowCommand):
            self._handle_resume_flow(state, flow_list, command)  # 其次复杂
        elif isinstance(command, CancelFlowCommand):
            self.handle_cancel_flow(state, flow_list)
        else:
            pass

    def _handle_set_slots(self, state: DialogueState,
                          command: SetSlotsCommand, flow_list: FlowsList):
        if not isinstance(command.slots, dict):
            raise ValueError('slots must be an object')
        if state.active_task is not None:
            flow = flow_list.get_flow_by_id(state.active_task.flow_id)
            if flow is None:
                raise ValueError('Unknown active flow')
            values = dict(command.slots)
            if 'selection_index' in values:
                from backend.task.flow.interaction import select
                values = {**select(state.active_task, values.pop('selection_index')), **values}
            updates = self.policies.validate_updates(flow, state, values)
            if updates:
                labels = [field_name(key, flow_list) for key in updates]
                logger.info('[参数解析] {}已核对本轮 {} 项参数，包括{}。',
                            flow.name or flow.id, len(labels), '、'.join(labels[:6]))
                logger.debug('参数字段 flow={} fields={}', flow.id, sorted(updates))
            policy = self.policies.get(flow)
            if policy:
                policy.apply_updates(state, flow, updates, self, flow_list)
            else:
                from backend.task.flow.confirmation import invalidate_confirmation
                invalidate_confirmation(state.active_task)
                state.set_slots(updates)

    def _handle_start_flow(self,
                           state: DialogueState,
                           command: StartFlowCommand,
                           flow_list: FlowsList):
        """
        开启业务任务：1)
        业务任务的流程ID: command.flow
        业务任务的流程名字：_readable_flow_name()
        :param state:
        :param command:
        :param flow_list:
        :return:
        """
        flow = flow_list.get_flow_by_id(command.flow)
        if not flow or not flow.routable or flow.id.startswith('system_') or not flow.start_step():
            raise ValueError('请选择可用的业务流程。')
        previous = state.active_task
        if previous and previous.flow_id == flow.id and not command.new_task:
            return
        state.end_active_system_task()
        if previous:
            state.interrupted_active_task()
            logger.info('[任务挂起] 已保留{}的进度和参数，切换至{}。',
                        self._readable_flow_name(previous.flow_id, flow_list), flow.name or flow.id)
        resumed = not command.new_task and restore(state, flow_list, self.policies,flow.id)
        name = self._readable_flow_name(flow.id,flow_list)
        if not resumed:
            state.start_active_task(TaskContext(
                flow_id=flow.id, step_id=flow.start_step().id, slots=initial_sources(state, flow),
            ))
        if previous and not resumed:
            self._activate_interrupted_system_task(state,flow_list,
                interrupted_flow_id=previous.flow_id,interrupted_flow_name=self._readable_flow_name(previous.flow_id,flow_list),
                started_flow_id=flow.id,started_flow_name=name)
        elif resumed:
            self._activate_resumed_system_flow(state,flow_list,resumed_flow_id=flow.id,resumed_flow_name=name)
        else:
            self._activate_start_system_task(state,flow_list,started_flow_id=flow.id,started_flow_name=name)

    @staticmethod
    def _readable_flow_name(flow_id: str, flow_list: FlowsList) -> str:

        flow = flow_list.get_flow_by_id(flow_id)

        return flow.name if flow.name else flow.id

    @staticmethod
    def _activate_start_system_task(state: DialogueState,
                                    flow_list: FlowsList,
                                    *,
                                    started_flow_id: str,
                                    started_flow_name: str
                                    ):

        flow = flow_list.get_flow_by_id("system_task_started")

        state.start_active_system_task(StartedSystemContext(
            flow_id=flow.id,
            step_id=flow.start_step().id,
            started_flow_id=started_flow_id,
            started_flow_name=started_flow_name
        ))

    @staticmethod
    def _activate_interrupted_system_task(state: DialogueState,
                                          flow_list: FlowsList,
                                          *,
                                          interrupted_flow_id: str,
                                          interrupted_flow_name: str,
                                          started_flow_id: str,
                                          started_flow_name: str
                                          ):

        flow = flow_list.get_flow_by_id("system_task_interrupted")
        state.start_active_system_task(InterruptedSystemContext(
            flow_id=flow.id,
            step_id=flow.start_step().id,
            interrupted_flow_id=interrupted_flow_id,
            interrupted_flow_name=interrupted_flow_name,
            started_flow_id=started_flow_id,
            started_flow_name=started_flow_name
        ))

    def _activate_resumed_system_flow(self,
                                      state: DialogueState,
                                      flow_list: FlowsList,
                                      resumed_flow_id: str,
                                      resumed_flow_name: str):

        flow = flow_list.get_flow_by_id("system_task_resumed")
        state.start_active_system_task(ResumedSystemContext(
            flow_id=flow.id,
            step_id=flow.start_step().id,
            resumed_flow_id=resumed_flow_id,
            resumed_flow_name=resumed_flow_name
        ))

    def _activate_cancel_system_flow(self,
                                     state: DialogueState,
                                     flow_list: FlowsList,
                                     *,
                                     cancel_flow_id: str,
                                     cancel_flow_name: str):

        flow = flow_list.get_flow_by_id("system_task_canceled")
        state.start_active_system_task(CanceledSystemContext(
            flow_id=flow.id,
            step_id=flow.start_step().id,
            canceled_flow_id=cancel_flow_id,
            canceled_flow_name=cancel_flow_name
        ))

    def handle_cancel_flow(self,
                           state: DialogueState,
                           flow_list: FlowsList):

        """
        取消当前业务流程、进入取消系统流程
        :param state:
        :param flow_list:
        :return:
        """

        task = state.active_task
        if task is None:
            return
        logger.info('[任务取消] 已按用户要求取消当前{}流程，保留已有文件。',
                    self._readable_flow_name(task.flow_id, flow_list))
        # 1. 激活系统的取消流程
        flow = flow_list.get_flow_by_id('system_task_canceled')
        if flow is None:
            state.end_active_task()
            state.end_active_system_task()
            return
        task_flow = flow_list.get_flow_by_id(task.flow_id)
        self._activate_cancel_system_flow(state,
                                          flow_list,
                                          cancel_flow_id=task_flow.id,
                                          cancel_flow_name=self._readable_flow_name(task_flow.id, flow_list)
                                          )
        state.end_active_task()

    def _handle_resume_flow(self,
                            state: DialogueState,
                            flow_list: FlowsList,
                            command: ResumeFlowCommand):

        target = next((t for t in reversed(state.paused_tasks)
                       if (not command.task_id or t.task_id == command.task_id)
                       and (not command.flow or t.flow_id == command.flow)), None)
        if not target:
            raise ValueError('未找到指定的挂起任务。')
        if state.active_task:
            previous_id = state.active_task.flow_id
            state.interrupted_active_task()
            logger.info('[任务挂起] 已保留{}的进度和参数，准备恢复{}。',
                        self._readable_flow_name(previous_id, flow_list),
                        self._readable_flow_name(target.flow_id, flow_list))
        restore(state, flow_list, self.policies, target.flow_id, target.task_id)
        self._activate_resumed_system_flow(state,flow_list,resumed_flow_id=target.flow_id,
            resumed_flow_name=self._readable_flow_name(target.flow_id,flow_list))
