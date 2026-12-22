"""Read-only executor. Arguments come from validated slots, never model-generated paths."""
import asyncio


from backend.domain.interaction import ActionResult
from .files import FILE_TOOLS, file_tools, inspect
from backend.infrastructure.sumo.demand_skills import checked_catalog
from backend.infrastructure.sumo.traffic_edit import preview_edit
from backend.skill_runtime.demand_models import DemandEdit
from backend.agent.tools.network_tasks import query_network
from backend.agent.tools.traffic_operations import demand_sources, query_demand
from backend.domain.demand_policy import QUERY, FIELDS


NETWORK_FIELDS = {
    'summary': (), 'search_roads': ('road_name', 'edge_ids'), 'road_details': ('road_name', 'edge_ids'),
    'lane_details': ('lane_ids', 'edge_ids', 'road_name'), 'connections': ('junction_id', 'edge_ids', 'road_name'),
    'search_junctions': ('junction_id', 'road_names', 'road_name'),
}
NETWORK = set(NETWORK_FIELDS)


def available_tools(state):
    task = state.active_task
    slots = task.slots

    def bound(kind):
        ref = task.resources.get('source_' + kind, {})
        return (state.current_session_id and ref.get('session_id') == state.current_session_id
                and ref.get('resource_id') and ref['resource_id'] == slots.get(kind + '_id'))

    files = file_tools(state)
    if not bound('network'):
        return files
    tools = files | {op for op, fields in NETWORK_FIELDS.items() if not fields or any(slots.get(k) for k in fields)}
    if bound('demand'):
        tools.update(op for op in QUERY if all(k in slots or k in ('interval', 'approach') for k in FIELDS[op]))
        if task.interaction.get('reroute_target'):
            tools.add('preview_reroute')
    return tools


async def execute(manager, state, tool):
    if tool not in available_tools(state):
        raise ValueError('Resource binding unavailable')
    task = state.active_task
    slots = task.slots
    if tool in FILE_TOOLS:
        return await inspect(manager, state, tool)
    if tool in NETWORK:
        params = {'operation': tool}
        params.update({k: slots[k] for k in NETWORK_FIELDS[tool] if slots.get(k)})
        _, message = await query_network(manager, state, params)
        return message

    if tool != 'preview_reroute':
        return await query_demand(manager, state, tool)
    sources = await demand_sources(manager, state)
    runtime = manager.skill_runtime
    model = DemandEdit(**sources, operation='reroute', road=slots['road_name'],
                       percentage=task.interaction['reroute_target'])
    catalog = await checked_catalog(model, runtime)
    preview = await asyncio.to_thread(preview_edit, catalog, model.options())
    return ActionResult(text='绕行预估（未执行）\n' + preview['text'])
