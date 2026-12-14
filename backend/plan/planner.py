import json
from dataclasses import asdict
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



class PlanSchemaError(ValueError):
    pass


class TurnPlanner:
    """
    意图分析器
    作用：根据任务自然语言 调用LLM 分析轨道类型
    """

    def __init__(self, llm=None):
        self.llm = llm

    async def predict(self,
                      state: DialogueState,
                      *,
                      flows: FlowsList) -> TurnPlan:
        """

        :param state:
        :return: 返回值是什么?(分析:定义数据模型)
        """

        # 1. 构建提示词
        inputs_prompt = self._build_inputs_prompt(state, flows)

        # 2. 调用LLM模型
        turn_plan = await self._predict_from_inputs_prompt(inputs_prompt, schema=build_decision_schema(flows))

        return turn_plan

    def _build_inputs_prompt(self,
                             state: DialogueState,
                             flows_list: FlowsList) -> Dict[str, Any]:
        """
        :param state:
        :return: 字典

        """

        # 1. 用户消息
        user_msg = HistoryBuilder._render_user_message(state.pending_turn.user_message)

        # 2. 历史对话(当前session的turns:后10轮：最近的10轮) 历史对话取多少 取哪些。【策略动态】
        current_conversation = HistoryBuilder.build(state.current_session().turns[-10:])

        # 3. 当前激活任务(业务任务)
        active_task_json = json.dumps({
            'flow': state.active_task.flow_id, 'step': state.active_task.step_id,
            'slots': {key: value for key, value in state.active_task.slots.items() if key != 'summary'},
        }, ensure_ascii=False) if state.active_task is not None else 'null'

        # 4. 中断任务
        interrupted_tasks_json = json.dumps([paused_task.to_dict() for paused_task in state.paused_tasks],
                                            ensure_ascii=False)

        # 5. 页面点击卡片获取的信息
        focused_object_json = json.dumps(state.focused_object.to_dict(),
                                         ensure_ascii=False) if state.focused_object is not None else 'null'

        # 6. 流程清单
        available_flows_json = json.dumps(
            {
                "flows": [{**{k: v for k, v in asdict(flow).items() if k in {'id', 'name', 'description', 'instructions'}},
                           'slots': [asdict(slot) for slot in flow.slots if not slot.read_only]}
                          for flow in flows_list.flows if flow.routable and not flow.id.startswith('system_')]
            },
            ensure_ascii=False,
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
        """
        1. 加载提示词模板
        2. 格式化模版
        3. 调用模型
        :param inputs_prompt:
        :return:
        """

        prompt_template_text = load_prompt("turn_plan")

        prompt_template = ChatPromptTemplate.from_messages([
            ('system', prompt_template_text),
            ('human', '{{ user_message }}'),
        ], template_format='jinja2')

        model = self.llm
        if model is None:
            try:
                model = get_llm()
            except (ValueError, ImportError) as exc:
                raise ModelConfigurationError('LLM configuration is missing or invalid') from exc
        try:
            structured = model.with_structured_output(schema, method='function_calling', strict=True, include_raw=True)
        except NotImplementedError as exc:
            raise ModelConfigurationError('Configured model must support structured tool calling') from exc
        chain = prompt_template | structured

        for attempt in range(2):
            try:
                response = await chain.ainvoke(inputs_prompt)
                raw = response.get('raw')
                if isinstance(response.get('parsing_error'),Exception):
                    raise response['parsing_error']
                if (response.get('parsing_error') is not None or response.get('parsed') is None
                        or raw is None or len(raw.tool_calls) != 1 or raw.invalid_tool_calls):
                    raise ValueError('Expected one schema-valid planning tool response')
                decision = schema.model_validate(response['parsed'])
                plan = decision_to_plan(decision)
                logger.info('Planner routes={} commands={}', decision.routes,
                    [command.command for command in plan.task.commands] if plan.task else [])
                return plan
            except (OutputParserException, ValueError, TypeError, KeyError) as exc:
                # Re-ask once using the original request; never execute/repair unknown commands locally.
                from pydantic import ValidationError
                detail = ('; '.join('.'.join(map(str,item['loc']))+': '+item['msg']
                    for item in exc.errors(include_input=False)[:6]) if isinstance(exc,ValidationError)
                    else type(exc).__name__)
                logger.warning('Planner schema validation failed: attempt={} error_type={} detail={}',
                               attempt + 1, type(exc).__name__,detail)
                if attempt:
                    raise PlanSchemaError('Model returned an invalid TurnPlan after one retry') from exc
                prompt_template = ChatPromptTemplate.from_messages([
                    ('system', prompt_template_text),
                    ('human', '{{ user_message }}'),
                    ('system', '上一次结构校验未通过。请只调用一次规划工具，遵守其字段类型和命令约束；不编造用户参数。校验提示：'+detail),
                ], template_format='jinja2')
                chain = prompt_template | structured


if __name__ == '__main__':
    # print(type(json.dumps([])))  # "[]"
    data = [{"name": "zs"}]

    print(json.dumps(data))  # "[{"name": "zs"}]"
