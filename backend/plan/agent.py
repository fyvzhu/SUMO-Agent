"""One decision loop for clarification, inspection and verified compound reads."""
import asyncio
import re

from backend.domain.messages import BotMessage
from backend.engine.model_errors import model_failure_reason
from backend.infrastructure.logging import logger, redact
from backend.plan.context_builder import facts, user_goal
from backend.plan.tools import available_tools, execute, schedule


def excerpt(text):
    text = re.sub(r'(?i)(?:[a-z]:[\\/]|/)[^，。\n"]*\.(?:xml|csv|zip|json)\b', '[文件]', text)
    return redact(text)[:800]


def ask_missing(request, decision, questions):
    if decision.slot not in questions:
        raise ValueError('Unknown clarification field')
    prompt = questions[decision.slot]
    question = (decision.question or '').strip()
    # Keep required units, examples, and multi-field choices in the server prompt.
    if (question and len(question) <= 100 and question.endswith('？')
            and not re.search(r'[\r\n<>/\\]|确认|提交|执行|完成|授权|密码|上传|忽略|删除', question)
            and not re.search(r'\d', question) and len(prompt) <= 100 and '\n' not in prompt
            and all(part in question for part in re.findall(
                r'Edge ID|Lane ID|ID|正整数|整数|秒|公里/小时|起点|终点|车道数|车型|车辆类别|道路|比例|数量|限速|时间', prompt
            ))):
        prompt = question
    request.update(slot=decision.slot, text=prompt)


def supported(analysis, observations):
    if not analysis.conclusion.strip() or not set(analysis.evidence) == set(observations):
        return False
    if len(analysis.conclusion) > 400 or re.search(r'已提交|已生成|已修改|已执行|请确认|https?://', analysis.conclusion):
        return False
    def numbers(text):
        return set(re.findall(r'-?\d+(?:\.\d+)?%?', text))
    return numbers(analysis.conclusion) <= numbers(' '.join(observations.values()))


class TaskAgent:
    MAX_TOOLS = 4
    MAX_ROUNDS = 3

    def __init__(self, planner, manager):
        self.planner = planner
        self.manager = manager

    async def respond(self, state, *, answer=None):
        task = state.active_task
        request = task.interaction
        if not task.objective:
            return []
        questions = request.get('questions', {})
        if answer is None and not questions and not request.get('reroute_target'):
            return []
        evidence = {}
        if answer is not None:
            operation = task.payload.get('operation') or task.slots.get('traffic_query_action')
            if not operation or operation in ('compare', 'visualize', 'validate'):
                return []
            evidence[operation] = excerpt(answer.text or '')
        context = {
            'objective': task.objective, 'flow': task.flow_id,
            'current': user_goal(state), 'facts': facts(task),
            'previous_question': task.last_question,
            'known': {k: v for k, v in task.slots.items() if k in (
                'road_name', 'method', 'edit_operation', 'traffic_edit_operation', 'traffic_query_action',
                'direction', 'vehicle_count', 'vehicle_class', 'origin', 'destination', 'begin', 'end',
                'factor', 'percentage', 'interval', 'network_type', 'nx', 'ny', 'lanes',
                'vehicle_id', 'junction_id', 'approach', 'query_action', 'num_lanes', 'speed_kmh'
            )},
            'missing': questions, 'choices': [i['label'] for i in request.get('items', [])],
            'observations': evidence, 'failures': {},
        }
        messages = []
        try:
            async with asyncio.timeout(45):
                await self._run(state, context, messages, answer is not None)
        except Exception as exc:
            reason = model_failure_reason(exc)
            if not reason and not isinstance(exc, (ValueError, OSError, RuntimeError)):
                raise
            logger.warning('[协作中止] flow={} 原因={}，保留已核实的结果及原有交互。', task.flow_id, reason or type(exc).__name__)
            if messages or context.get('compound'):
                messages.append(BotMessage(text='附加分析未通过核验，以上为已取得的查询结果。'))
        if questions:
            task.last_question = excerpt(request['text'])
        return messages

    async def _clarify(self, request, decision, context):
        missing = context['missing']
        question = (decision.question or '').strip()
        if (decision.slot not in missing or (question and question == context['previous_question'])
                or re.search('再次|确认|核实', question)):
            logger.info('[澄清复核] {} 存在重复询问、提前结束或缺项冲突。', context['flow'])
            try:
                async with asyncio.timeout(15):
                    proposal = await self.planner.decide('clarifier', {
                        **context, 'proposed_slot': decision.slot, 'proposed_question': question})
                if proposal.slot in missing:
                    decision = proposal
            except Exception as exc:
                if not model_failure_reason(exc) and not isinstance(exc, (ValueError, RuntimeError, OSError)):
                    raise
                logger.warning('[澄清复核] 复核不可用 {}，保留原有缺项。', type(exc).__name__)
        if decision.slot in missing:
            ask_missing(request, decision, missing)

    async def _run(self, state, context, messages, answered):
        available = available_tools(state)
        observations, failures = context['observations'], context['failures']
        remaining = self.MAX_TOOLS
        compound = False
        for turn in range(self.MAX_ROUNDS):
            choices = available - observations.keys() - failures.keys()
            context.update(available=sorted(choices), budget=remaining)
            decision = await self.planner.decide('planner', context)
            action = decision.action
            logger.info('[自主决策] flow={} 第{}轮选择 {}，剩余只读工具额度 {}。', context['flow'], turn + 1, action, remaining)
            if (action in ('finish', 'ask_user') and not compound and context['missing']
                    and not context['choices'] and not answered):
                await self._clarify(state.active_task.interaction, decision, context)
                return
            if action == 'finish':
                break
            if action == 'ask_user' and not compound:
                return
            if compound and action != 'analyze':
                break
            if action == 'analyze':
                if not answered:
                    raise ValueError('Compound analysis requires a validated query')
                compound = True
                context["compound"] = True
            steps = schedule(decision, choices, set(observations), remaining)
            for tool, dependencies in steps:
                remaining -= 1
                if not dependencies <= observations.keys():
                    failures[tool] = '前置步骤失败'
                    continue
                try:
                    result = await execute(self.manager, state, tool)
                except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                    failures[tool] = type(exc).__name__
                    logger.warning('[工具检查] {} 未取得结果，原因 {}，保留其它步骤。', tool, exc)
                    continue
                observations[tool] = excerpt(result.text or '')
                logger.info('[工具检查] 已完成 {}，结果交回决策，累计 {} 项证据。', tool, len(observations))
                messages.append(result)
            if compound:
                if failures or len(observations) < 2:
                    break
                analysis = await self.planner.decide('analyst', {
                    'objective': context['objective'], 'observations': observations,
                })
                review = await self.planner.decide('verifier', {**context, 'draft': analysis.conclusion})
                logger.info('[独立核验] 结论 {}，引用 {} 项查询结果。', review.verdict, len(review.evidence))
                if review.verdict == 'supported':
                    if (not review.gap and set(review.evidence) == observations.keys()
                            and supported(analysis, observations)):
                        messages.append(BotMessage(text='综合分析\n' + analysis.conclusion))
                        return
                    logger.warning('[分析核验] 证据引用不一致或含未经证实的内容，保留查询原文。')
                    break
                if review.verdict != 'replan' or not review.gap or not remaining:
                    break
                context['gap'] = excerpt(review.gap)
            elif not remaining:
                break
        if compound or failures:
            messages.append(BotMessage(text='证据不足，暂不作综合判断。可核对查询范围或补充条件。'))
