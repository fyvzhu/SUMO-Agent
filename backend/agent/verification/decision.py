"""Keep explicit user constraints across turns; reject silent scope changes."""
import re
from backend.domain.quantities import extract, lane_change
from backend.infrastructure.logging import logger
from .models import Conflict

_FIELDS = {
    'junction_id': r'(?:路口|交叉口|junction)\s*(?:ID|编号|号)?\s*[:：为]?\s*',
    'lane_ids': r'(?:车道|lane)\s*(?:ID|编号)?\s*[:：为]?\s*',
    'edge_ids': r'(?:道路|路段|edge)\s*(?:ID|编号)\s*[:：为]?\s*',
}


def capture(task, text):
    """Only explicit identifiers. Do not treat numbers of lanes as identifiers."""
    for field, pattern in _FIELDS.items():
        found = re.findall(pattern + r'[\x60"“]?([-+\w.#:]+)', text, re.I | re.ASCII)
        found = [v.rstrip('.') for v in found if any(c.isdigit() for c in v)
                 or (v.isascii() and v.isalpha() and v.lower() not in {'id','edge','lane','junction','od','gps'}
                     and re.search(r'(?:ID|编号)\s*[:：为]?\s*[\"“\x60]?' + re.escape(v), text, re.I))]
        if field == 'lane_ids':
            found = [v for v in found if re.search(r'_\d+$',v)]
        if field == 'edge_ids' and re.search(r'(?:ID|编号)\s*[:：为]?\s*[-\w.#]+\s*(?:、|和|及|与|,|，)\s*[-\w.#]+', text, re.ASCII):
            task.constraints.pop(field,None)
            continue
        if found and re.search(r'不要查|不查|排除|忽略|而非|不是', text):
            task.constraints.pop(field, None)
            continue
        if len(found) == 1:
            task.constraints[field] = found[0]
            if field == 'lane_ids':
                task.constraints.pop('edge_ids', None)
            elif field == 'edge_ids' and re.search(r'改为|改成|换成|整条', text):
                task.constraints.pop('lane_ids', None)
        elif found:
            task.constraints.pop(field, None)
    if re.search(r'全网|整个路网|所有路口', text) and '连接' in text:
        task.constraints.pop('junction_id', None)


def _check_grid_proposals(task, values, text, event):
    """Do not treat the grid size, a distance or a lane count as evidence for another field."""
    evidence = ' '.join([task.objective, *(h.get('user', '') for h in task.history), text])
    remaining, sizes = re.subn(r'\d+\s*[xX×*]\s*\d+', '', evidence)
    if not sizes:
        return
    other_units = {
        'lanes': r'\d+(?:\.\d+)?\s*(?:千米|公里|米|km|m)',
        'road_length_m': r'(?:\d+|[一二三四五六七八九十两单双]+)\s*(?:条(?:车道)?|车道)',
    }
    for key, other in other_units.items():
        if key not in values or key in task.slots:
            continue
        rest = re.sub(other, '', remaining, flags=re.I)
        if not re.search(r'\d|[一二三四五六七八九十两百千万]|单车道|双车道|沿用|同上', rest):
            values.pop(key)
            logger.info('[参数核验] event={} 未提供 {}，保留待澄清状态', event, key)


def normalize_quantities(task, values, text, event):
    """Keep the exact span and normalize only fields proposed for this operation."""
    if task.kind not in {'real_network_generation', 'traffic_query', 'network_query',
                         'network_edit', 'traffic_edit', 'traffic_generation'}:
        return {}
    if task.skill == 'simplified-network-generation-skill':
        _check_grid_proposals(task, values, text, event)
    sources = {}
    for key in values:
        source = extract(key, text, proposed=True)
        if not source:
            previous = task.parameter_sources.get(key, {})
            if previous.get('kind') == 'literal' and 'normalized_value' in previous:
                if not re.fullmatch(r'\s*(?:改为|改成)?[+\-−负]?\d+(?:\.\d+)?\s*', text):
                    # A later turn may repeat previously supplied fields in the
                    # model's tool call. Preserve the original evidence and units.
                    sources[key] = previous
                    values[key] = previous['normalized_value']
            continue
        expected = source['normalized_value']
        if values[key] != expected:
            logger.bind(task_id=task.task_id).info(
                '[参数换算] event={} category=E06 field={} 原单位={} 已按原文更正',
                event, key, source['original_unit'])
        values[key] = expected
        sources[key] = dict(event=event, kind='literal', **source)
    return sources


def check_interval(task, text, event):
    if task.slots.get('traffic_query_action') == 'time_distribution':
        source = extract('interval', text)
        if source:
            task.slots['interval'] = source['normalized_value']
            task.parameter_sources['interval'] = dict(event=event, kind='literal', **source)


def check_lane_change(task, text, event, op):
    if op != 'set_lane_count':
        task.constraints.pop('lane_change', None)
        return
    relative = lane_change(text)
    if relative:
        task.constraints['lane_change'] = dict(event=event, **relative)
    elif extract('num_lanes', text) or re.fullmatch(r'\s*\d+\s*', text):
        task.constraints.pop('lane_change', None)


def validate_scope(task, op):
    slots = task.slots
    constraints = task.constraints
    if op in ('connections','turn_ratio','search_junctions'):
        expected = constraints.get('junction_id')
        if expected and not slots.get('junction_id') and not any(
                slots.get(k) for k in ('road_names','center_lon','edge_ids','lane_ids','road_name')):
            # A unique literal ID is recoverable without asking the user to repeat it.
            slots['junction_id'] = expected
        if expected and expected != slots.get('junction_id'):
            raise Conflict('scope_mismatch',['junction_id'], {'requested':expected, 'actual':slots.get('junction_id')})
        if op == 'turn_ratio' and constraints.get('edge_ids') and not slots.get('approach'):
            slots['approach'] = constraints['edge_ids']
    if op in ('set_permissions','set_speed','lane_details'):
        lane = constraints.get('lane_ids')
        if lane and (slots.get('lane_ids') != [lane] or slots.get('edge_ids') or slots.get('road_name')):
            raise Conflict('scope_mismatch',['lane_ids','edge_ids'], {'only_lane':lane})
    if op in ('edge_usage','reroute','scale_local','road_details','set_speed','set_permissions'):
        edge = constraints.get('edge_ids')
        if edge and op in ('road_details', 'edge_usage') and not any(
                slots.get(k) for k in ('lane_ids', 'edge_ids', 'road_name')):
            # An exact ID is a query target, never authorization to edit.
            if op == 'road_details':
                slots['edge_ids'] = [edge]
            else:
                slots['road_name'] = edge
        if edge and not slots.get('lane_ids') and [edge] != (slots.get('edge_ids') or [slots.get('road_name')]):
            raise Conflict('scope_mismatch',['edge_ids','road_name'], {'requested_edge':edge})
