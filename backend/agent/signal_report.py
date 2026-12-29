"""Generate grounded report sections and retry only the rejected fields."""

import asyncio
import json
from time import monotonic

from backend.infrastructure.logging import logger
from .signal_facts import evidence
from .signal_review import Issue, check, chat_text


SECTIONS = {
    'chat': 'facts 选主指标最优和基准变化，insight 写约80字实际应用启示和局限。',
    'summary': 'facts 选主指标最优，insight 说明读者需要关注的影响因素。',
    'comparison': 'facts 选主指标与基准的差异，insight 提出可能原因。',
    'tradeoffs': '结合等待、排队和到达车辆数讨论取舍及可能原因。',
    'efficiency': 'facts 选服务端耗时和远程调用数据，insight 解释并行机制及局限。',
    'limitations': '本次观测的局限和可能的样本偏差。',
    'recommendation': '依据用户目标和已测指标给出有条件的建议及复核方法。',
}


def draft_schema(fields):
    point = dict(
        type='object',
        required=['facts', 'insight'],
        additionalProperties=False,
        properties={
            'facts': dict(
                type='array',
                items=dict(type='string'),
                maxItems=4,
                description='完整事实的键，如 best.att、s1.att.delta、s1.seconds.vs.s2。只写键，不带花括号。',
            ),
            'insight': dict(
                type='string',
                maxLength=240,
                description='用“可能与…”“这意味着…”“建议复核…”等方式只写原因假设、影响或下一步。事实已由 facts 展示。',
            ),
        },
    )
    properties = {}
    for field in fields:
        spec = (
            point
            if field in ('chat', 'summary')
            else dict(type='array', items=point, minItems=1, maxItems=5)
        )
        properties[field] = dict(spec, description=SECTIONS[field])
    return dict(
        title='Draft',
        type='object',
        properties=properties,
        required=list(properties),
        additionalProperties=False,
    )


async def generate(data, feedback):
    from deepagents import create_deep_agent
    from deepagents.backends import StateBackend
    from langchain.agents.middleware import AgentMiddleware
    from langchain.agents.structured_output import ToolStrategy
    from langchain_core.messages import HumanMessage, SystemMessage
    from backend.agent.skill_discovery import skill_files
    from backend.infrastructure.llm import get_llm

    docs = skill_files()
    base = '/skills/simulation-report-skill/'
    paths = [
        '/skills/simulation-analysis-skill/SKILL.md',
        base + 'SKILL.md',
        base + 'references/evidence-rules.md',
    ]
    paths.append(base + 'references/' + ('review-checklist.md' if feedback else 'report-structure.md'))
    instructions = '\n'.join(docs[p] for p in paths)

    class ReportOnly(AgentMiddleware):
        async def awrap_model_call(self, request, handler):
            return await handler(
                request.override(tools=[], tool_choice='Draft', system_message=SystemMessage(instructions))
            )

    # Parse JSON first so that a malformed field cannot discard valid sibling fields.
    graph = create_deep_agent(
        model=get_llm(),
        backend=StateBackend(),
        middleware=[ReportOnly()],
        response_format=ToolStrategy(draft_schema(feedback or SECTIONS), handle_errors=False),
    )
    context = {k: v for k, v in data.items() if k not in ('leaders', 'changes')}
    payload = json.dumps(
        dict(
            context,
            revision=feedback,
            task=(
                '为读者撰写数据之后的解读。facts 自动显示完整结果。insight 从解释或后续验证直接开始，'
                '不复述实验结果、策略名、数值或排名。'
            ),
        ),
        ensure_ascii=False,
        allow_nan=False,
    )
    result = await graph.ainvoke({'messages': [HumanMessage(payload)]}, {'recursion_limit': 6})
    return result['structured_response']


async def analyze(info, objective):
    started = monotonic()
    data = evidence(info, objective)
    accepted, feedback = {}, {}
    for attempt in (1, 2):
        fields = list(feedback or SECTIONS)
        logger.info(
            '[信号报告] 尝试={} 种子={} 策略数={} 生成字段={}',
            attempt,
            data['seed'],
            len(data['strategies']),
            fields,
        )
        try:
            draft = await asyncio.wait_for(generate(data, feedback), timeout=90)
        except Exception as exc:
            logger.warning(
                '[信号报告] 调用失败 尝试={} 类型={} 保留已核验段落', attempt, type(exc).__name__
            )
            break
        feedback = {}
        for field in fields:
            raw = draft.get(field) if isinstance(draft, dict) else None
            try:
                accepted[field] = check(field, raw, data)
            except Issue as exc:
                logger.warning('[信号报告] 尝试={} 字段={} 原因={}', attempt, field, exc.code)
                feedback[field] = str(exc)
        if not feedback:
            break

    missing = [k for k in SECTIONS if k not in accepted]
    status = 'ready' if not missing else 'partial' if accepted else 'unavailable'
    if 'chat' not in accepted:
        accepted['chat'] = accepted.get('summary') or info['ranking']
        if status == 'unavailable':
            accepted['chat'] += '模型分析未生成。已保留指标、图表、数据报告和回放。'
    else:
        accepted['chat'] = chat_text(accepted['chat'], accepted.get('limitations', []))
    logger.info('[信号报告] 完成 状态={} 未通过字段={} 分析耗时={:.2f} 秒', status, missing, monotonic()-started)
    return dict(status=status, missing=missing, **accepted)
