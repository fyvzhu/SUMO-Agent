"""Keep explicit user constraints across turns; reject silent scope changes."""
import re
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


def check_interval(task, text, event):
    """A user-specified bin must not silently fall back to the query default."""
    if task.slots.get('traffic_query_action') != 'time_distribution':
        return
    matches = re.findall(
        r'(?:按每?|每隔?|间隔(?:为|改为|设为)?)\s*([+-]?\d{1,10}(?:\.\d+)?)\s*(秒钟?|分钟|小时)'
        r'(?=\s*(?:间隔|为?一?个?区间|统计|分组|一组|划分|[，,。！!]|$))', text)
    if len(matches) != 1 or re.search(r'不要|改成|改用|而非|不按|还是|或者|[？?]', text):
        return
    number, unit = matches[0]
    seconds = float(number) * {'秒':1,'秒钟':1,'分钟':60,'小时':3600}[unit]
    task.slots['interval'] = seconds
    task.parameter_sources['interval'] = dict(event=event, kind='literal', excerpt=number + unit)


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
