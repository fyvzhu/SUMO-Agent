"""Review individual report fields before publishing any model text."""

import re

from backend.infrastructure.logging import logger
from .signal_facts import statements

NUMBER = re.compile(
    r'\d|[零〇一二两三四五六七八九十百千万]+(?:轮|辆|秒|倍|次|个种子|个交叉口|个百分点)|百分之|千分之|[%％]'
)
SIGNIFICANCE_CAVEAT = re.compile(
    r'(?:需|待|建议|复测以|以便|以|再)(?:进一步)?(?:验证|检验|评估)(?:其|差异的?)?(?:统计学?)?显著性|'
    r'(?:未|没有|尚未|不|缺乏|缺少)(?:做过?|进行过?|开展|作)?(?:统计学?)?显著性检验|'
    r'(?:无法|不能|不足以)(?:判断|说明|证明|推断|得出|认定)(?:差异)?(?:具有|存在)?(?:统计学?)?显著性'
)
RELATION = re.compile(
    r'高于|低于|快于|慢于|优于|劣于|长于|短于|高出|不及|不如|超过|'
    r'最[优差快慢短长多少高低佳]|排名第|首选|领先|更[快慢高低长短]|耗时较[长短]|'
    r'(?:耗时|计算时间|运行时间)(?:有所|明显)?(?:增加|减少|延长|缩短)'
)
LIMIT = re.compile(
    r'尚未|无法|不能|未测|未提供|未采集|待验证|缺少|缺乏|需(?:要)?(?:实测|补充|验证)|建议(?:采集|监测|监控|检查|复核)'
)


class Issue(ValueError):
    def __init__(self, code, hint):
        self.code = code
        super().__init__(f'{code}，{hint}')


def unique(parts, seen):
    for text in parts:
        key = re.sub(r'[\s，,。！？!?、；;]+', '', text).casefold()
        if key and key not in seen:
            seen.add(key)
            yield text


def sentences(text):
    return (s.strip() for s in re.split(r'(?<=[。！？!?])', text) if s.strip())


def chat_text(chat, limitations):
    # Use only verified model content when a repeated opening was removed.
    seen = set()
    result = ''.join(unique(sentences(chat), seen))
    if len(result) < 110:
        for point in limitations:
            for sentence in unique(sentences(point), seen):
                if len(result) + len(sentence) <= 180:
                    result += sentence
                if len(result) >= 135:
                    return result
            if len(result) >= 110:
                break
    return result


def review_prose(text, data):
    # Allow explicit experiment settings. Other measurements must be bound to a strategy and a unit.
    plain = re.sub(rf'(?:随机)?种子\s*(?:为|是|=)?\s*{data["seed"]}(?![\d.])', '', text)
    plain = re.sub(
        r'(?:各|每种|每个)?(?:算法|策略)?(?:均|各|只|仅)?(?:进行|执行|运行|仿真|评测|跑)了?\s*(?:一|1)次',
        '',
        plain,
    )
    if NUMBER.search(plain):
        raise Issue('unverified_literal', '数据请在 facts 选取对应键，实验次数可写“每种策略只运行一次”')
    if '显著' in SIGNIFICANCE_CAVEAT.sub('', plain):
        raise Issue('unsupported_inference', '单次实验只描述观测差异，可说明未进行统计显著性检验')
    if re.search(r'互为因果|证明了?因果|(?:直接|立即|优先)(?:部署|上线|推广)|任何(?:路网|场景|策略|算法|.*机制)|未导致排队转移', plain):
        raise Issue('unsupported_inference', '单次仿真仅支持当前场景的观测，提出假设和复测建议')
    unknown = ['绿灯利用', '显存', 'GPU占用', '算力消耗', '能耗']
    if not any('speed' in s['values'] for s in data['strategies'].values()):
        unknown.extend(['车速', '行驶速度', '平均速度', '行车速度'])
    if not any('intersection_delay' in s['values'] for s in data['strategies'].values()):
        unknown.extend(['路口延误', '交叉口延误'])
    if any(w in plain for w in unknown) and not LIMIT.search(plain):
        raise Issue('unobserved_metric', '此项缺少实测数据，只能提示未测量或建议补充验证')
    if re.search(
        r'瓶颈|主要延迟|主要耗时来源|远超实际计算|推理效率|算力成本更', plain
    ) and not LIMIT.search(plain):
        raise Issue('unsupported_attribution', '等待涵盖执行和轮询，无法归因于排队或推理')
    if RELATION.search(plain):
        raise Issue(
            'unsupported_relation',
            '比较请用 s1.seconds.vs.s2 等引用，最值用 best，建议用 pick，勿自行添加方向',
        )
    if re.search(r'[{}<>|#\[\]\\\x00-\x1f]|://', plain):
        raise Issue('invalid_format', '仅用纯文本及有效引用')
    for s in data['strategies'].values():
        for name in (s['name'], s['id']):
            pattern = re.escape(name).replace('_', '[-_ ]?')
            if name.isascii():
                pattern = rf'(?<![a-z]){pattern}(?![a-z])'
            if re.search(pattern, plain, re.I):
                raise Issue(
                    'unbound_strategy', '请用完整事实指明策略，选择建议用 pick.指标，不另写策略名称'
                )


def timing_reference(key):
    return key in ('total','wait','submit','download') or 'seconds' in key.split('.')


def check(section, content, data):
    scalar = section in ('chat', 'summary')
    points = [content] if scalar else content
    if not isinstance(points, list) or not 1 <= len(points) <= 5:
        raise Issue('invalid_field', '请按字段类型提交单个要点或要点数组')
    cited, seen = set(), set()
    output = []
    has_insight = False
    rejected = None
    for point in points:
        if not isinstance(point, dict) or set(point) != {'facts', 'insight'}:
            raise Issue('invalid_field', '每个要点必须有 facts 和 insight')
        keys, insight = point['facts'], point['insight']
        if (
            not isinstance(keys, list)
            or len(keys) > 4
            or not all(isinstance(k, str) for k in keys)
            or not isinstance(insight, str)
            or len(insight) > 240
        ):
            raise Issue('invalid_field', '提供最多四个事实键和一段简短解释')
        if section == 'efficiency' and keys and not any(map(timing_reference, keys)):
            logger.debug('[信号报告] 省略耗时章节中与计时无关的要点')
            continue
        try:
            parts = statements(data, (key for key in keys if key not in cited))
        except KeyError:
            raise Issue('unknown_reference', '引用不存在或指标缺测，请查看 facts') from None
        cited.update(keys)
        text = re.sub(r'\s+', ' ', insight.strip())
        for sentence in sentences(text):
            try:
                review_prose(sentence, data)
            except Issue as exc:
                # Drop a repeated or unsupported assertion, never rewrite its direction.
                logger.debug('[信号报告] 省略未核验句 字段={} 原因={}', section, exc.code)
                rejected = exc
                continue
            if 'seed' in keys and re.search(r'运行一次.*种子', sentence):
                parts = [part for part in parts if part != data['facts']['seed']+'。']
            parts.append(sentence)
            has_insight = True
        paragraph = ''.join(unique(parts, seen))
        if paragraph:
            output.append(paragraph)
    if rejected and not has_insight:
        raise rejected
    if not output:
        raise Issue('empty', '请提供有内容的分析')
    if section == 'efficiency' and not any(map(timing_reference, cited)):
        raise Issue('missing_timing', '请引用本次耗时数据')
    if section == 'chat' and len(output[0]) > 220:
        raise Issue('too_long', '精简聊天摘要至约一百五十字')
    if section in ('chat', 'summary', 'comparison'):
        m = data['primary']
        required = 'no_rank' if 'no_rank' in data['facts'] else 'best.' + m
        if required not in cited and (
            section != 'comparison'
            or required == 'no_rank'
            or not any(k.endswith('.' + m) or f'.{m}.' in k for k in cited)
        ):
            raise Issue('missing_primary', f'在 facts 数组中加入 {required}')
    return output[0] if scalar else output
