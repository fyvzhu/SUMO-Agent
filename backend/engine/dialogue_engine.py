import time
from typing import Dict, Any
import copy
import inspect
import logging
from langchain_core.exceptions import OutputParserException
from backend.engine.model_errors import model_failure_reason

logger = logging.getLogger(__name__)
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
        if user_message.sender_id != state.sender_id:
            raise ValueError('Message sender does not own this dialogue')
        for session in state.sessions:
            for turn in session.turns:
                if turn.user_message.message_id == user_message.message_id:
                    return ProcessResult(sender_id=state.sender_id, message_id=user_message.message_id,
                                         messages=turn.bot_messages)
        # 1. 开启Session
        self._prepare_session(state)

        # 2. 开启turn
        self._begin_turn(state, user_message)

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

        # 6. 返回
        return ProcessResult(
            sender_id=user_message.sender_id,
            message_id=user_message.message_id,
            messages=msgs
        )




    def _prepare_session(self, state: DialogueState) -> None:
        """

        :param self:
        :param state:  会话状态
        :return:
        """

        # 1. 获取当前session是否存在
        current_session: Session = state.current_session()

        # 2. 判断session是否存在
        # 2.1 session不存在
        if current_session is None:
            state.start_session()
            return

        # 2.2 session存在
        # a) 检查session是否可用(规则：会话时间 是否超时) 超时(1)关闭当前session (2)清空session的相关信息 (3)开启session)
        now = time.time()
        if now - current_session.last_activity_at > 60 * 60:
            state.close_session()
            state.reset_running_state_for_new_session()
            state.start_session()
        # b) 存在且可用 (更新当前session的激活时间)
        else:
            current_session.last_activity_at = now
        return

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
        if self.task_handler.processor.policies.handles_turn(flow, state):
            return await self.task_handler.handle(state, commands=[])
        # LLM is the primary planner; never replace failed planning with intent rules.
        try:
            turn_plan = await turn_planner.predict(state, flows=flows)
        except Exception as exc:
            reason = model_failure_reason(exc)
            if isinstance(exc, PlanSchemaError):
                reason = ClarifyReason.PLAN_SCHEMA
            elif reason is None and isinstance(exc, (OutputParserException, ValueError, TypeError, KeyError)):
                reason = ClarifyReason.INVALID_PLAN
            if reason is None:
                raise  # Programming errors must not masquerade as bad model output.
            logger.warning('Turn planning failed: sender=%s message=%s category=%s error_type=%s',
                           state.sender_id, state.pending_turn.user_message.message_id,
                           reason.value, type(exc).__name__)
            return await self.clarify_responder.respond(state, reason)

        # 2. 校验
        validated = self.turn_validator.validate(state, turn_plan, flow_list=flows)

        # 2.1 如果校验不通过，需要意图澄清器澄清意图
        if not validated.valid:
            return await self.clarify_responder.respond(state, validated.reason)

        # 2.2 如果校验通过，执行对应某一条轨道进行对应的处理

        if turn_plan.task is not None:
            snapshot = copy.deepcopy((state.active_task, state.paused_tasks, state.active_system_task))
            try:
                return await self.task_handler.handle(state, commands=turn_plan.task.commands)
            except ValueError:
                state.active_task, state.paused_tasks, state.active_system_task = snapshot
                return await self.clarify_responder.respond(state, ClarifyReason.INVALID_PARAMETERS)
        else:
            try:
                return await self.chit_chat_handler.handle(state)
            except Exception as exc:
                reason = model_failure_reason(exc)
                if reason is None:
                    raise
                logger.warning('Chat response failed: category=%s error_type=%s', reason.value, type(exc).__name__)
                return await self.clarify_responder.respond(state, reason)

    async def _handle_obj_msg(self, user_message: UserMessage,
                              state: DialogueState,
                              flows: FlowsList) -> list[BotMessage]:

        obj = user_message.object
        if obj is None or obj.type not in {'network', 'job'}:
            return [BotMessage(text='只支持 network 或 job 对象。')]
        if self.job_manager is None:
            return [BotMessage(text='当前未配置对象查询服务，无法验证此对象。')]
        try:
            if obj.type == 'job':
                record = self.job_manager.get_job(owner_id=state.sender_id, job_id=obj.id)
            else:
                record = self.job_manager.get_network(owner_id=state.sender_id, network_id=obj.id)
            if inspect.isawaitable(record):
                record = await record
        except (KeyError, ValueError, PermissionError):
            return [BotMessage(text='找不到此对象，或你无权访问。')]
        if not isinstance(record, dict) or str(record.get('id', '')) != obj.id:
            return [BotMessage(text='找不到此对象，或你无权访问。')]
        allowed = {'job_id', 'network_id', 'status', 'progress', 'parameters', 'metadata', 'error'}
        verified = FocusedObject(id=obj.id, type=obj.type,
                                title='真实路网任务' if obj.type == 'job' else '真实路网',
                                attributes={key: value for key, value in record.items() if key in allowed})
        state.set_focused_object(verified)
        summary = ', '.join(f'{key}: {value}' for key, value in verified.attributes.items())
        return [BotMessage(text=f'已核验 {verified.title}（{verified.id}）。{summary}。你希望了解什么？不会自动启动分析。', object=verified)]
