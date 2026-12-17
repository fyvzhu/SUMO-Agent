import time
import copy
from backend.infrastructure.logging import logger
from langchain_core.exceptions import OutputParserException
from backend.engine.model_errors import model_failure_reason

from backend.domain.state import DialogueState, Session
from backend.domain.messages import UserMessage, ProcessResult, BotMessage, MessageType, FocusedObject
from backend.plan.planner import TurnPlanner, PlanSchemaError
from backend.task.handler import TaskHandler
from backend.chitchat.handler import ChitChatHandler
from backend.task.flow.flows import FlowsList
from backend.plan.turn_validator import TurnPlanValidator
from backend.clarify.responder import ClarifyResponder
from backend.plan.turn_plan import ClarifyReason


class DialogueEngine:
    """
    调度中心（只协调各个组件、身上的各个组件真正干活）
    """

    def __init__(self,
                 turn_planner: TurnPlanner,
                 turn_validator: TurnPlanValidator,
                 clarify_responder: ClarifyResponder,
                 task_handler: TaskHandler,
                 chit_chat_handler: ChitChatHandler,
                 job_manager=None
                 ):
        self.turn_planner = turn_planner
        self.turn_validator = turn_validator  # TurnPlan校验器（负责校验）
        self.clarify_responder = clarify_responder  # 意图澄清器（响应澄清的内容）
        self.task_handler = task_handler  # 处理轨道是业务任务的
        self.chit_chat_handler = chit_chat_handler
        self.job_manager = job_manager

    async def handle_dialogue(self, state: DialogueState,
                              user_message: UserMessage) -> ProcessResult:
        if user_message.user_id != state.user_id:
            raise ValueError('Message sender does not own this dialogue')
        if user_message.session_id:
            state.select_session(user_message.session_id)
        for session in state.sessions:
            for turn in session.turns:
                if (user_message.session_id and session.session_id!=user_message.session_id
                        and turn.user_message.session_id!=user_message.session_id):
                    continue
                if turn.user_message.message_id == user_message.message_id:
                    return ProcessResult(user_id=state.user_id, message_id=user_message.message_id,
                                         messages=turn.bot_messages,session_id=session.session_id)
        # 1. 开启Session
        self._prepare_session(state)

        if user_message.interaction_id and (not state.active_task or
                state.active_task.interaction.get('id') != user_message.interaction_id):
            raise ValueError('当前操作已失效，请使用最新任务消息。')

        # 2. 开启turn
        self._begin_turn(state, user_message)
        logger.bind(session_id=state.current_session_id).info(
            '[请求处理] 已接收{}消息，会话 {} 第 {} 轮，正在核对任务上下文。',
            '文本' if user_message.type is MessageType.TEXT else '资源',
            state.current_session().label, len(state.current_session().turns)+1)

        # 3. 判断消息类型
        # 3.1 文本消息类型
        # 意图分析 → if 底下的 self._handle_text_msg(…) 做的事情
        # (1)准备LLM的提示词
        # (2)调用LLM  → TurnPlanner
        # (3)校验(防幻觉) → TurnPlanValidator
        # (4)分流处理三条轨道(调用对应的xxxHandler.handle())
        if user_message.type is MessageType.TEXT:
            msgs = await self._handle_text_msg(state,
                                               self.turn_planner,
                                               self.task_handler.flows)
        else:
            msgs = await self._handle_obj_msg(user_message, state, self.task_handler.flows)

        # 4. 更新turn中的BotMessage
        state.pending_turn.bot_messages.extend(msgs)

        # 5. 提交
        state.commit_turn()
        logger.debug('Dialogue turn committed session_id={} turn_id={} messages={}',
            state.current_session_id,state.current_session().turns[-1].turn_id,len(msgs))

        # 6. 返回
        return ProcessResult(
            user_id=user_message.user_id,
            message_id=user_message.message_id,
            messages=msgs,
            active_interaction_id=state.active_task.interaction.get("id") if state.active_task else None,
            session_id=state.current_session_id
        )




    def _prepare_session(self, state):
        from backend.task.flow.lifecycle import prepare_session
        prepare_session(state,time.time())

    def _begin_turn(self, state: DialogueState, user_message: UserMessage):
        state.begin_turn(user_message)

    async def _handle_text_msg(self, state: DialogueState,
                               turn_planner: TurnPlanner,
                               flows: FlowsList,
                               ) -> list[BotMessage]:
        """
        处理文本类型消息
        :param state:
        :param turn_planner:
        :return:
        """

        task = state.active_task
        flow = flows.get_flow_by_id(task.flow_id) if task else None
        from backend.task.flow.interaction import reply
        from backend.service.path_inputs import handle_direct_reply, run_with_paths, split_paths
        from backend.task.flow.retry import retry_reply
        retry = await retry_reply(self, state)
        if retry is not None:
            return retry
        paths = split_paths(state.pending_turn.user_message.text or '')
        direct = await handle_direct_reply(self,state,paths)
        if direct is not None:
            return direct
        commands = reply(state,flow)
        if commands is not None:
            return await self.task_handler.handle(state,commands=commands)
        if self.task_handler.processor.policies.handles_turn(flow, state):
            return await self.task_handler.handle(state, commands=[])
        # LLM is the primary planner; never replace failed planning with intent rules.
        try:
            started = time.monotonic()
            turn_plan = await turn_planner.predict(state, flows=flows)
        except Exception as exc:
            reason = model_failure_reason(exc)
            if isinstance(exc, PlanSchemaError):
                reason = ClarifyReason.PLAN_SCHEMA
            elif reason is None and isinstance(exc, (OutputParserException, ValueError, TypeError, KeyError)):
                reason = ClarifyReason.INVALID_PLAN
            if reason is None:
                raise  # Programming errors must not masquerade as bad model output.
            logger.warning('[任务规划] 本轮规划失败（{}），需重新澄清，异常类型 {}',
                           reason.value, type(exc).__name__)
            return await self.clarify_responder.respond(state, reason)

        # 2. 校验
        validated = self.turn_validator.validate(state, turn_plan, flow_list=flows)

        # 2.1 如果校验不通过，需要意图澄清器澄清意图
        if not validated.valid:
            logger.warning('[规划校验] 任务规划被拒绝，原因 {}，当前流程 {}，转入澄清',validated.reason,
                state.active_task.flow_id if state.active_task else '-')
            return await self.clarify_responder.respond(state, validated.reason)

        target = flow
        if turn_plan.task:
            for command in turn_plan.task.commands:
                if getattr(command, 'flow', None):
                    target = flows.get_flow_by_id(command.flow)
                    break
        intent = (target.name or target.id if target else '业务任务') if turn_plan.task else '日常对话'
        logger.info('[任务规划] 已识别为{}，规划结构和执行指令校验通过，耗时 {:.0f} 毫秒。',
                    intent, (time.monotonic()-started)*1000)
        # 2.2 如果校验通过，执行对应某一条轨道进行对应的处理

        if turn_plan.task is not None:
            snapshot = copy.deepcopy((state.active_task, state.paused_tasks, state.active_system_task))
            try:
                from backend.task.flow.source_selection import ground_sources
                commands = ground_sources(state, target, turn_plan.task.commands)
                return await run_with_paths(self, state, commands, paths)
            except ValueError as exc:
                logger.warning('[参数校验] 流程 {} 的参数未通过校验，已中止本次执行，原因 {}',
                               state.active_task.flow_id if state.active_task else '-',str(exc)[:500])
                state.active_task, state.paused_tasks, state.active_system_task = snapshot
                return await self.clarify_responder.respond(state, ClarifyReason.INVALID_PARAMETERS)
        else:
            try:
                return await self.chit_chat_handler.handle(state)
            except Exception as exc:
                reason = model_failure_reason(exc)
                if reason is None:
                    raise
                logger.warning('[闲聊回复] 模型回复失败，类别 {}，异常类型 {}', reason.value, type(exc).__name__)
                return await self.clarify_responder.respond(state, reason)

    async def _handle_obj_msg(self, user_message: UserMessage,
                              state: DialogueState,
                              flows: FlowsList) -> list[BotMessage]:

        from backend.service.resource_service import handle_resource
        return await handle_resource(self, state, user_message)
