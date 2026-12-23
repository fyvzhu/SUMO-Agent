"""Check explicit quantities against the current operation, not unrelated numbers."""
from decimal import Decimal
import re

from .validation import InputError

_NUMBER = r'(?P<value>[+−负-]?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*'
_DISTANCE = r'千米|公里|米(?!/)|km(?!/)|m(?!/|[a-z])'
_CHANGE = r'(?:改成|改为|改到|换成|调整为|调整到|设为|设置为)'
_PREFIX = {
    'radius_km': '半径', 'radius_m': '半径',
    'road_length_m': '道路长度|路段长度|间距|边长',
    'speed_kmh': '限速|速度上限|速度',
    'lanes': '每个?方向|单向|车道数(?:量)?', 'num_lanes': '车道数(?:量)?|车道',
    'interval': '按每?|每隔?|间隔|分组时长',
    'begin': '开始(?:发车)?时间|起始时间', 'end': '结束(?:发车)?时间|截止时间',
}
_UNITS = {
    'radius_km': _DISTANCE, 'radius_m': _DISTANCE, 'road_length_m': _DISTANCE,
    'speed_kmh': r'米每秒|米/秒|公里每小时|千米每小时|公里/小时|km/h|kmh|m/s',
    'lanes': '条(?:车道)?|车道', 'num_lanes': '条(?:车道)?|车道',
    'interval': '秒钟?|分钟|小时', 'begin': '秒钟?|分钟|小时', 'end': '秒钟?|分钟|小时',
    'factor': '[%％倍]', 'percentage': '[%％]',
}
_SCALING = r'增加到|减少到|增加至|减少至|缩至|缩减至|扩大到|扩大至|提高到|降低到|增加|提高|减少|降低|缩小到|调整为|改为|改成|放大到'
_NEGATED = re.compile(r'(?:不要|不按|而非|不是|取消|不再|别用|不用|并非|不)\s*$')
_AMBIGUOUS = re.compile(r'或者|还是|或是?|二选一')


def _value(field, value, unit, qualifier):
    if field == 'factor':
        if unit == '倍':
            if qualifier in ('增加', '减少', '提高', '降低'):
                raise InputError('E06','unclear_factor',[field],'请明确调整后是原车流的多少倍')
            return value
        fraction = value / 100
        if qualifier in ('增加', '提高', '减少', '降低'):
            if value < 0:
                raise InputError('E06','conflicting_sign',[field],'请核实增减方向和比例的符号')
            return 1 + fraction if qualifier in ('增加','提高') else 1 - fraction
        return fraction
    if field in ('radius_m','road_length_m','radius_km'):
        metres = value * (1000 if unit in ('千米','公里','km') else 1)
        return metres / 1000 if field == 'radius_km' else metres
    if field == 'speed_kmh' and unit in ('m/s','米每秒','米/秒'):
        return value * Decimal('3.6')
    if unit in ('小时','分钟'):
        return value * (3600 if unit == '小时' else 60)
    return value


def extract(field, text, *, proposed=False):
    """Only bind a labelled quantity or an unambiguous reply in the requested unit family."""
    if field not in _UNITS or not text:
        return None
    prefix = _PREFIX.get(field, _SCALING if field == 'factor' else '绕行比例|绕行|让')
    lead = rf'(?P<label>{prefix})\s*(?:为|是|[:：]|{_CHANGE})?\s*(?:原来(?:的)?)?'
    # A bare reply is accepted only when it occupies the entire answer.
    number = _NUMBER + rf'(?P<unit>{_UNITS[field]})'
    pattern = rf'(?:{lead}|(?P<edit>{_CHANGE})\s*|(?P<bare>^\s*)){number}'
    candidates = []
    negated = False
    for m in re.finditer(pattern, text, re.I):
        before, after = text[:m.start()], text[m.end():]
        if _NEGATED.search(before) or re.search(r'不要|不是|不按|而非',m.group()):
            negated = True
            continue
        if m['bare'] is not None and after.strip(' 。！!，,') and not (
                field=='percentage' and '绕行' in after):
            continue
        if m['edit'] and before.strip() not in ('', '请'):
            # An unlabelled correction can refer to the preceding quantity only
            # when no other field intervenes.
            since = before[candidates[-1].end():] if candidates else before
            if not candidates or not re.fullmatch(r'[\s，,。；;]*(?:不对|更正|请|最后|还是|现在|再)*', since):
                continue
        if field == 'interval' and not re.match(r'\s*(?:间隔|为?一?个?区间|统计|分组|一组|划分|[，,。！!]|$)', after):
            continue
        if _AMBIGUOUS.match(after.lstrip()) or (candidates and not (
                m['edit'] or re.search(_CHANGE,m.group()) or re.search(_CHANGE,before[candidates[-1].end():]))):
            raise InputError('E06','ambiguous_quantity',[field],'存在多个可能的取值，请明确最终值')
        candidates.append(m)
    if not candidates:
        if proposed and negated:
            raise InputError('E06', 'negated_quantity', [field], '该数值已被否定，请明确最终值')
        return None
    m = candidates[-1]
    raw = Decimal(re.sub(r'[\s,]', '', m['value'].replace('−','-').replace('负','-')))
    normalized = _value(field, raw, m['unit'].lower(), m['label'])
    def number_value(v):
        return int(v) if v == v.to_integral_value() else float(v)
    return dict(excerpt=m.group().strip(), original_value=number_value(raw), original_unit=m['unit'],
                normalized_value=number_value(normalized))


def explicit_edit(slots, text):
    """Recognize only a standalone correction to an existing, unambiguous field."""
    command = re.sub(r'^(?:请)?(?:把|将)?', '', text.strip())
    command = re.sub(r'[，,。；;\s]*(?:其[他它余]不变)?[。！!]*$', '', command)
    matches = []
    for key in slots.keys() & _UNITS.keys():
        try:
            source = extract(key, command)
        except InputError:
            continue
        if (source and source['excerpt'] == command and
                (re.search(_CHANGE, command) or (key in _PREFIX and re.match(_PREFIX[key], command)))):
            matches.append((key, source['normalized_value']))
    return matches[0] if len(matches) == 1 else None


def lane_change(text):
    """A relative lane count needs a verified road, not a guessed base."""
    match = re.search(r'(?:再|车道数(?:量)?\s*)?(增加|加|减少|减)\s*(\d+)\s*条(?:车道)?', text)
    if not match or _NEGATED.search(text[:match.start()]):
        return None
    return dict(excerpt=match.group(), delta=int(match[2]) * (1 if '加' in match[1] else -1))
