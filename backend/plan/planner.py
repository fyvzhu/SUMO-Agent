import json
from typing import Dict, Any
from langchain_core.prompts import ChatPromptTemplate
from backend.infrastructure.llm import get_llm, ModelConfigurationError
from backend.domain.state import DialogueState
from backend.plan.turn_plan import TurnPlan
from backend.prompts.loader import load_prompt
from backend.task.flow.flows import FlowsList
from backend.prompts.history_builder import HistoryBuilder
from backend.plan.schema import build_decision_schema, decision_to_plan
from langchain_core.exceptions import OutputParserException
from backend.infrastructure.logging import logger
from backend.plan.decisions import ROLES
from backend.plan.specialist import review_plan
from backend.plan.turn_validator import TurnPlanValidator


class PlanSchemaError(ValueError):
    pass


class TurnPlanner:
    """
    意图分析器
    作用：根据任务自然语言 调用LLM 分析轨道类型
    """

    def __init__(self, llm=None, validator=None):
        self.llm = llm
        self.validator = validator or TurnPlanValidator()

    async def predict(self, state: DialogueState, *, flows: FlowsList) -> TurnPlan:
        """

        :param state:
        :return: 返回值是什么?(分析:定义数据模型)
        """

        # 1. 构建提示词
        inputs_prompt = self._build_inputs_prompt(state, flows)

        # 2. 调用LLM模型
        current = state.active_task.flow_id if state.active_task else None
        turn_plan = await self._predict_from_inputs_prompt(
            inputs_prompt, schema=build_decision_schema(flows, current, idle=current is None)
        )
        commands = turn_plan.task.commands if turn_plan.task else []
        if current and commands and commands[0].command == 'start_flow' and commands[0].flow != current:
            target = flows.get_flow_by_id(commands[0].flow)
            if target and target.routable and not target.id.startswith('system_'):
                inputs_prompt = self._build_inputs_prompt(state, flows, target.id)
                result = await self._predict_from_inputs_prompt(
                    inputs_prompt, schema=build_decision_schema(flows, target.id)
                )
                if not result.task or not result.task.commands or result.task.commands[0] != commands[0]:
                    raise PlanSchemaError('切换任务时两次规划不一致')
                turn_plan = result

        return await review_plan(self, state, flows, turn_plan)

    def _build_inputs_prompt(
        self, state: DialogueState, flows_list: FlowsList, target=None
    ) -> Dict[str, Any]:
        """
        :param state:
        :return: 字典

        """

        # 1. 用户消息
        user_msg = HistoryBuilder._render_user_message(state.pending_turn.user_message)

        # 2. 历史对话(当前session的turns:后10轮：最近的10轮) 历史对话取多少 取哪些。【策略动态】
        current_conversation = HistoryBuilder.build(state.current_session().turns[-10:])

        from backend.plan.context_builder import context

        active_task_json, interrupted_tasks_json, focused_object_json, available_flows_json = context(
            state, flows_list, target
        )

        return {
            "user_message": user_msg,
            "current_conversation": current_conversation,
            "active_task_json": active_task_json,
            "interrupted_tasks_json": interrupted_tasks_json,
            "focused_object_json": focused_object_json,
            "available_flows_json": available_flows_json,
        }

    async def _predict_from_inputs_prompt(self, inputs_prompt: Dict[str, Any], *, schema) -> TurnPlan:
        decision = await self._structured(inputs_prompt, schema, load_prompt('turn_plan'))
        plan = decision_to_plan(decision)
        logger.debug("Planner routes={} commands={}", decision.routes, [c.command for c in decision.commands])
        return plan

    async def decide(self, role, context):
        schema, prompt = ROLES[role]
        return await self._structured(
            {'user_message': json.dumps(context, ensure_ascii=False)}, schema, load_prompt(prompt),
            attempts=1 if role == 'clarifier' else 2,
        )

    async def _structured(self, inputs_prompt, schema, prompt_template_text, *, attempts=2):
        prompt_template = ChatPromptTemplate.from_messages(
            [
                ('system', prompt_template_text),
                ('human', '{{ user_message }}'),
            ],
            template_format='jinja2',
        )

        model = self.llm
        if model is None:
            try:
                model = get_llm()
            except (ValueError, ImportError) as exc:
                raise ModelConfigurationError('LLM configuration is missing or invalid') from exc
        try:
            structured = model.with_structured_output(
                schema, method='function_calling', strict=True, include_raw=True
            )
        except NotImplementedError as exc:
            raise ModelConfigurationError('Configured model must support structured tool calling') from exc
        chain = prompt_template | structured

        for attempt in range(attempts):
            try:
                response = await chain.ainvoke(inputs_prompt)
                raw = response.get('raw')
                if isinstance(response.get('parsing_error'), Exception):
                    raise response['parsing_error']
                if (
                    response.get('parsing_error') is not None
                    or response.get('parsed') is None
                    or raw is None
                    or len(raw.tool_calls) != 1
                    or raw.invalid_tool_calls
                ):
                    raise ValueError('Expected one schema-valid planning tool response')
                return schema.model_validate(response['parsed'])
            except (OutputParserException, ValueError, TypeError, KeyError) as exc:
                # Re-ask once using the original request; never execute/repair unknown commands locally.
                from pydantic import ValidationError

                detail = (
                    '; '.join(
                        '.'.join(map(str, item['loc'])) + ': ' + item['msg']
                        for item in exc.errors(include_input=False)[:6]
                    )
                    if isinstance(exc, ValidationError)
                    else type(exc).__name__
                )
                logger.warning(
                    '[规划校验] 第 {} 次模型输出不符合约定，异常类型 {}，详情 {}',
                    attempt + 1,
                    type(exc).__name__,
                    detail,
                )
                if attempt + 1 == attempts:
                    raise PlanSchemaError('Model returned an invalid structured decision') from exc
                prompt_template = ChatPromptTemplate.from_messages(
                    [
                        ('system', prompt_template_text),
                        ('human', '{{ user_message }}'),
                        (
                            'system',
                            '上一次结构校验未通过。请只调用一次规划工具，遵守其字段类型和命令约束；不编造用户参数。校验提示：'
                            + detail,
                        ),
                    ],
                    template_format='jinja2',
                )
                chain = prompt_template | structured
