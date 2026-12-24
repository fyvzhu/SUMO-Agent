"""One evidence-bound Deep Agents response for the report and job notification."""
import asyncio
import json
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.signals.metrics import METRICS, EXTRA, paired


Point = Annotated[str, Field(min_length=1, max_length=240)]
Points = Annotated[list[Point], Field(min_length=1, max_length=5)]


class Draft(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, str_min_length=1, str_max_length=650)
    chat: str = Field(max_length=260, description='约150字的中文聊天回复，单段。回答用户问题，引用关键数据并交代适用条件。')
    summary: str = Field(max_length=260, description='报告导读，概括本场景的发现和主要权衡，独立于聊天回复。')
    comparison: Points = Field(description='用基准与对照的主指标均值比较各策略。')
    stability: Points = Field(description='分析跨种子波动、有效样本和同种子比较。')
    tradeoffs: Points = Field(description='结合其余指标讨论权衡与可能解释。')
    efficiency: Points = Field(description='区分远程等待、计算耗时和交通收益。')
    limitations: Points = Field(description='本次数据不能说明什么，可能有哪些偏差。')
    recommendation: Points = Field(description='结合目标给出有条件的选择建议和复核实验。')


def evidence(info, rows, objective):
    timing = info['timing']
    refs = {k: f'{timing[k+"_seconds"]:.3f} 秒' for k in ('total','submit','wait','download')}
    pairs = paired(rows, info['baseline'])
    strategies = {}
    for i, row in enumerate(info['summary'], 1):
        sid = f's{i}'
        key = row['strategy']
        strategies[sid] = dict(name=info['labels'][key], kind=info['kinds'][key],
                               baseline=key == info['baseline'], metrics=row, paired=pairs.get(key))
        refs[sid+'.name'] = info['labels'][key]
        if key in timing['algorithm_seconds']:
            refs[sid+'.seconds'] = f"{timing['algorithm_seconds'][key]:.3f} 秒"
        for m, label in {**METRICS, **EXTRA}.items():
            if m not in row:
                continue
            prefix = f'{sid}.{m}'
            unit = label.split('(')[1][:-1]
            refs[prefix+'.valid'] = f"{row[m+'_valid']} 轮"
            for suffix in ('', '_std', '_delta'):
                v = row[m+suffix]
                if v is None or (suffix == '_delta' and key == info['baseline']):
                    continue
                if suffix == '_delta' and m != 'completion':
                    value = f'{v:+.2f}%'
                else:
                    value = f'{v:.4f}' if m == 'completion' else f'{v:.2f}'
                    value += ' ' + unit
                refs[prefix+suffix.replace('_','.')] = value
            for outcome, count in pairs.get(key, {}).get(m, {}).items():
                refs[prefix+'.'+outcome] = f'{count} 轮'
    refs.update({k: str(v) for k,v in info['scene'].items()})
    refs['rounds'] = f"{len(info['seeds'])} 轮"
    refs['window'] = f"{info['begin']} 至 {info['end']} 秒"
    return dict(objective=objective, primary=info['primary'], scene=info['scene'], seeds=info['seeds'],
                strategies=strategies, timing=timing, runs=rows, refs=refs)


async def generate(data, feedback):
    from deepagents import create_deep_agent
    from deepagents.backends import StateBackend
    from langchain.agents.middleware import AgentMiddleware
    from langchain.agents.structured_output import ToolStrategy
    from langchain_core.messages import HumanMessage, SystemMessage
    from backend.agent.skill_discovery import skill_files
    from backend.infrastructure.llm import get_llm

    docs = skill_files()
    instructions = '\n'.join(docs[f'/skills/simulation-{role}-skill/SKILL.md']
                             for role in ('analysis','report'))

    required = [k for k in data['refs'] if k.endswith('.'+data['primary'])]
    instructions += '\ncomparison 必须原样逐个使用以下占位符（含基准）：' + '、'.join('{'+k+'}' for k in required)
    instructions += ('\nchat 约 150 个字符，包含数字和标点。chat、summary 和 comparison 只描述已测量指标。'
                     '未测量的现象仅在局限与建议中作为待验证问题。禁止使用“显著”一词。')
    if not data['timing']['algorithm_seconds']:
        instructions += '\n未提供单独算法耗时。efficiency 只能说明端到端时间构成，明确无法比较算法耗时。'

    class ReportOnly(AgentMiddleware):
        async def awrap_model_call(self, request, handler):
            # Only the structured response is bound. No filesystem, planning or delegation tools.
            return await handler(request.override(tools=[], tool_choice='Draft',
                                 system_message=SystemMessage(instructions)))

    graph = create_deep_agent(model=get_llm(), backend=StateBackend(), middleware=[ReportOnly()],
                              response_format=ToolStrategy(Draft, handle_errors=False))
    payload = json.dumps(dict(data, revision=feedback), ensure_ascii=False, allow_nan=False)
    from langchain.agents.structured_output import StructuredOutputError
    try:
        result = await graph.ainvoke({'messages':[HumanMessage(payload)]}, {'recursion_limit':6})
    except StructuredOutputError as exc:
        raise ValueError('invalid_report_schema') from exc
    return result['structured_response']


class CitationError(ValueError):
    def __init__(self, section, code, detail):
        self.section, self.code = section, code
        super().__init__(f'{section} {code}，{detail}')


def render(draft, refs, primary):
    """Expand citations only from this run. Missing observations never yield a numeric reference."""
    texts = {}
    referenced = set()
    names = sorted((v for k,v in refs.items() if k.endswith('.name')),key=len,reverse=True)
    problems = []
    unobserved = ['绿灯利用率','绿灯利用效率','利用绿灯时间','绿灯利用水平']
    if not any(key.endswith('.speed') for key in refs):
        unobserved.extend(['车速','行驶速度','平均速度','行车速度'])
    if not any(key.endswith('.intersection_delay') for key in refs):
        unobserved.extend(['路口延误','交叉口延误'])

    def paragraph(section, value):
        keys = re.findall(r'\{([\w.]+)\}', value)
        if any(k not in refs for k in keys):
            problems.append(CitationError(section, 'unknown_reference', '删除不存在的引用，仅可使用 refs 中的键'))
        plain = re.sub(r'\{[\w.]+\}', '', value)
        for name in names:
            plain = plain.replace(name, '')
        if section in {'chat','summary','comparison'} and any(word in plain for word in unobserved):
            problems.append(CitationError(section, 'unobserved_metric',
                            '未提供相关观测，请删除有关'+ '、'.join(w for w in unobserved if w in plain)+'的判断'))
        if '显著' in plain:
            problems.append(CitationError(section, 'unsupported_inference', '未做统计检验。全文不得出现“显著”，请直接描述观测变化'))
        literal = re.search(r'[零一二两三四五六七八九十百千万]+(?:轮|辆|秒|倍|次|个种子|个交叉口|个百分点)|'
                            r'\d+(?:\.\d+)?|百分之|千分之|[%％]', plain)
        if literal:
            problems.append(CitationError(section, 'unverified_literal',
                                f'不要直接写“{literal[0][:12]}”。轮次用 {{rounds}} 或对应指标引用，其余未提供的数值请删除'))
        if re.search(r'[{}<>|#\[\]\\\x00-\x1f]|://', plain):
            problems.append(CitationError(section, 'invalid_format', '每个字段只用一段纯文本'))
        if section == 'comparison':
            referenced.update(keys)
        if problems:
            return ''

        def expand(match):
            number = refs[match[1]]
            suffix = match[2] or ''
            if number.endswith(' 轮') and suffix.strip() in ('轮','轮次','个','次'):
                return number.removesuffix(' 轮') + suffix.strip()
            if suffix and number.endswith(' '+suffix.strip()):
                return number
            return number + suffix

        return re.sub(r'\{([\w.]+)\}(\s*(?:辆/交叉口|辆/秒|米/秒|秒|轮次?|次|个(?=种子)))?', expand, value)

    for section, content in draft.model_dump().items():
        texts[section] = ([paragraph(section, v) for v in content] if isinstance(content, list)
                          else paragraph(section, content))
    if problems:
        first, *others = problems
        if others:
            first.add_note('。'.join(dict.fromkeys(map(str,others))))
        raise first
    if len(texts['chat']) > 220:
        raise CitationError('chat','too_long','将聊天回复精简至约一百五十字')
    required = {k for k in refs if k.endswith('.'+primary)}
    if not required <= referenced:
        raise CitationError('comparison','missing_primary','缺少主指标均值引用 ' + ', '.join(sorted(required-referenced)))
    return texts


async def analyze(info, rows, objective):
    data = evidence(info, rows, objective)
    feedback = ''
    for attempt in (1, 2):
        try:
            draft = await asyncio.wait_for(generate(data, feedback), timeout=90)
            result = render(draft, data['refs'], info['primary'])
            logger.info('[信号报告] 分析通过，策略数={} 轮次={} 尝试={}',len(info['summary']),len(rows),attempt)
            return dict(status='ready', **result)
        except CitationError as exc:
            logger.warning('[信号报告] 正文核验失败，尝试={} 段落={} 原因={}',attempt,exc.section,exc.code)
            feedback = f'请依据校验反馈修正草稿，保留其他正确段落，输出完整 Draft。{exc}'
            feedback += '。'.join(getattr(exc, '__notes__', []))
            data = dict(data, previous_draft=draft.model_dump())
        except ValueError as exc:
            logger.warning('[信号报告] 结构错误，尝试={} 类型={}',attempt,type(exc).__name__)
            feedback = '上次输出结构错误，chat 和 summary 必须是短字符串，其他字段必须是字符串数组，每组约两点。'
        except Exception as exc:
            logger.warning('[信号报告] 模型调用失败，保留评测数据。异常类型={}',type(exc).__name__)
            break
    return dict(status='unavailable', chat='评测已完成，模型分析未生成。已保留指标、图表、数据报告和回放。')
