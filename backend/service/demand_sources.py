"""Session-scoped source pairs for querying and revising existing demand."""

import asyncio
import hashlib

from backend.domain.messages import FocusedObject
from backend.domain.resources import ResourceRef
from backend.task.flow.interaction import ask


def _is_demand(record):
    return record.get('parameters', {}).get('network_type') == 'traffic' or record.get('type') == 'demand'


async def source_record(manager, owner, session_id, role, resource_id):
    """Only accept a current-session NET or actual demand, never a candidate route pool."""
    if not session_id or not resource_id or role not in {'source_network', 'source_demand'}:
        raise ValueError('请提供当前会话的有效路网和车流。')
    row = await manager.get_network(owner, resource_id, session_id=session_id)
    if row:
        if (role == 'source_demand') != _is_demand(row):
            raise ValueError('资源类型不匹配，请重新选择文件。')
    elif role == 'source_demand' and getattr(manager, 'upload_store', None):
        row = await asyncio.to_thread(manager.upload_store.get_input, owner, resource_id, session_id)
        if row['role'] != role:
            raise ValueError('当前任务需要源车流，不能使用候选路线池。')
    if not row or row['id'] != resource_id or row.get('session_id', session_id) != session_id:
        raise ValueError('资源不属于当前会话或已不可用。')
    return row


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


async def resolve_source(manager, owner, session_id, role, resource_id):
    """Re-open through the owning store at execution time and hash the actual input bytes."""
    row = await source_record(manager, owner, session_id, role, resource_id)
    if row.get('type') == 'demand_input':
        path = await asyncio.to_thread(
            manager.upload_store.input_path, owner, resource_id, session_id, verify_origin=True
        )
        digest = row['sha256']
    else:
        if role == 'source_network' and row.get('parameters', {}).get('network_type') == 'uploaded':
            await manager.verify_source(owner, resource_id, session_id)
        kind = 'network' if role == 'source_network' else 'routes'
        path = await manager.artifact(owner, resource_id, kind, session_id=session_id)
        if not path:
            raise ValueError('所选文件不可用，请重新提供。')
        digest = await asyncio.to_thread(_digest, path)
        if kind == 'routes' and row.get('metadata', {}).get('demand_sha256', digest) != digest:
            raise ValueError('已保存的车流文件已变化，请重新提供。')
    return row, path, digest


def remember_sources(state):
    """Persist the validated pair through the existing per-session focus mechanism."""
    task = state.active_task
    demand = task.resources['source_demand']
    state.set_focused_object(FocusedObject(
        id=demand['resource_id'],
        type='demand_input' if demand['source'] == 'uploaded' else 'demand',
        title=demand['filename'],
        attributes={'role': 'source_demand', 'network_id': task.slots['network_id']},
    ))


def pair_selection(state, current):
    """Two consecutive sidebar selections before a task form an explicit pair."""
    previous = state.focused_object
    turns = state.current_session().turns
    last = turns[-1].user_message.object if turns else None
    if not previous or not last or last.id != previous.id:
        return

    def demand(obj):
        return obj.type == 'demand' or obj.attributes.get('role') == 'source_demand'

    if current.type == 'network' and demand(previous):
        current.attributes['demand_id'] = previous.id
    elif previous.type == 'network' and demand(current):
        current.attributes['network_id'] = previous.id


async def _choices(manager, state, role):
    owner, sid = state.user_id, state.current_session_id
    if role == 'source_network':
        return await manager.list_networks(owner, session_id=sid)
    rows = await manager.list_traffic(owner, session_id=sid)
    store = getattr(manager, 'upload_store', None)
    if store:
        inputs = await asyncio.to_thread(store.list_inputs, owner, sid)
        rows = [*rows, *(row for row in inputs if row['role'] == role)]
    return rows


async def _select(manager, state, role, reference):
    if reference:
        try:
            return await source_record(manager, state.user_id, state.current_session_id, role, reference), []
        except ValueError:
            pass
    rows = await _choices(manager, state, role)
    if reference:
        matches = [row for row in rows if reference in (
            row.get('filename'), row.get('name'), row.get('parameters', {}).get('network_name')
        )]
        if len(matches) == 1:
            return matches[0], []
        return None, matches
    return None, rows


def _prompt(task, role, rows, reason):
    network = role == 'source_network'
    slot = 'network_id' if network else 'demand_id'
    label = '路网（.net.xml）' if network else '车流（.rou.xml）'
    text = f'请提供{label}。'
    if not task.resources:
        text = '需要路网（.net.xml）和车流（.rou.xml），可以一起提供或分别提供。'
        if rows:
            text += f'也可以选择以下{label}。'
    elif reason and {'source_network', 'source_demand'} <= task.resources.keys():
        rows = [row for row in rows if row['id'] != task.resources[role]['resource_id']]
        text = '请替换路网（.net.xml）或车流（.rou.xml）。'
        if rows:
            text += f'也可以选择以下{label}。'
    return ask(
        task,
        (reason + '\n' if reason else '') + text,
        role=role,
        resource_type='demand_pair',
        roles=['source_network', 'source_demand'],
        files=[
            dict(label=label, provided=key in task.resources and key != role)
            for key, label in (('source_network', '路网'), ('source_demand', '车流'))
        ],
        items=[
            {'label': f"{row.get('filename') or row['name']}（{row['id']}）", 'updates': {slot: row['id']}}
            for row in rows
        ],
    )


async def hydrate_sources(manager, state, reason=''):
    """Prefer explicit references, then the generated ROU's parent and prior session selection."""
    task = state.active_task
    slots, focus = task.slots, state.focused_object
    if not state.current_session_id:
        raise ValueError('请选择有效的会话。')
    replacing = slots.get('upload_role')
    demand = slots.get('demand_reference') or slots.get('demand_id')
    network = slots.get('network_reference') or slots.get('network_id')
    last_demand = last_network = None
    if focus and (focus.type == 'demand' or focus.attributes.get('role') == 'source_demand'):
        last_demand, last_network = focus.id, focus.attributes.get('network_id')
    elif focus and focus.type == 'network':
        last_demand, last_network = focus.attributes.get('demand_id'), focus.id
    demand = demand or last_demand
    pending = {}
    for role, kind in (('source_demand', 'demand'), ('source_network', 'network')):
        if role == replacing:
            pending[role] = (await _choices(manager, state, role), reason)
            continue
        reference = demand if kind == 'demand' else network
        if kind == 'network' and not reference and focus and focus.type == 'network':
            reference = focus.id
        row, matches = await _select(manager, state, role, reference)
        if not row:
            message = ''
            if reference:
                message = '找到多个同名文件，请选择具体版本。' if matches else '当前会话中找不到指定文件。'
            pending[role] = (matches, message)
            continue
        slots[kind + '_id'] = row['id']
        slots.pop(kind + '_reference', None)
        task.resources[role] = ResourceRef.from_record(row, kind, state.current_session_id).to_dict()
        if kind == 'demand' and (not network or network == slots.get('_paired_network')):
            params = row.get('parameters', {})
            parent = last_network if row['id'] == last_demand else None
            parent = parent or params.get('parent_network_id') or params.get('network_id')
            if parent:
                network = slots['_paired_network'] = parent
    if pending:
        role = replacing or next(iter(pending))
        return _prompt(task, role, *pending[role])
    return None
