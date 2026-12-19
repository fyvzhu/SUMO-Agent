"""Read-only executor. Arguments come from validated slots, never model-generated paths."""
import asyncio
from graphlib import TopologicalSorter

from backend.domain.messages import BotMessage
from backend.infrastructure.sumo.demand_skills import checked_catalog
from backend.infrastructure.sumo.traffic_edit import preview_edit
from backend.skill_runtime.demand_models import DemandEdit
from backend.task.action.sumo.network_operations import render_result
from backend.task.action.sumo.demand import query_demand
from backend.task.flow.demand_policy import QUERY, FIELDS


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

    if not bound('network'):
        return set()
    tools = {op for op, fields in NETWORK_FIELDS.items() if not fields or any(slots.get(k) for k in fields)}
    if bound('demand'):
        tools.update(op for op in QUERY if all(k in slots or k in ('interval', 'approach') for k in FIELDS[op]))
        if task.interaction.get('reroute_target'):
            tools.add('preview_reroute')
    return tools


def schedule(decision, available, completed, remaining):
    """Validate the entire graph before executing any step."""
    graph = {step.tool: set(step.depends_on) for step in decision.steps}
    allowed = {'inspect': NETWORK, 'query': set(QUERY), 'preview': {'preview_reroute'},
               'analyze': NETWORK | set(QUERY)}[decision.action]
    if len(graph) != len(decision.steps) or len(graph) > remaining or not graph.keys() <= available & allowed:
        raise ValueError('Tool selection outside available scope or budget')
    if any(deps - graph.keys() - completed for deps in graph.values()):
        raise ValueError('Unknown dependency')
    order = TopologicalSorter({key: deps - completed for key, deps in graph.items()}).static_order()
    return [(tool, graph[tool]) for tool in order]


async def execute(manager, state, tool):
    if tool not in available_tools(state):
        raise ValueError('Resource binding unavailable')
    task = state.active_task
    slots = task.slots
    if tool in NETWORK:
        params = {'operation': tool}
        params.update({k: slots[k] for k in NETWORK_FIELDS[tool] if slots.get(k)})
        result = await manager.query_network(
            state.user_id, slots['network_id'], params, session_id=state.current_session_id
        )
        return BotMessage(text=render_result(result))

    ids = {key: slots[key] for key in ('network_id', 'demand_id')}
    files = await manager.demand_files(state.user_id, state.current_session_id, ids)
    runtime = manager.skill_runtime
    if tool == 'preview_reroute':
        model = DemandEdit(**ids, **files, operation='reroute', road=slots['road_name'],
                           percentage=task.interaction['reroute_target'])
        catalog = await checked_catalog(model, runtime)
        preview = await asyncio.to_thread(preview_edit, catalog, model.options())
        return BotMessage(text='绕行预估（未执行）\n' + preview['text'])
    return await query_demand(runtime, {**ids, **files}, tool, slots)
