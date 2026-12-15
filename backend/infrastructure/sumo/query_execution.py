"""Shared, read-only query dispatch for SkillRuntime and CLI-independent API use."""
import asyncio
from pathlib import Path

from backend.infrastructure.logging import logger
from backend.skill_runtime.models import SkillResult
from .network_query import NetworkCatalog


class QueryTargetError(ValueError):
    """A precise, safe identifier error suitable for parameter collection."""


def normalize_query_targets(parameters,catalog):
    edge_ids=parameters.edge_ids
    lane_ids=parameters.lane_ids
    operation=parameters.operation
    if operation == 'visualize' and (parameters.road_name or any(v is not None for v in
            (parameters.center_lon, parameters.center_lat, parameters.radius_m))):
        selection = catalog.search_roads(parameters.road_name, edge_ids or None,
            parameters.center_lon, parameters.center_lat, parameters.radius_m)
        if not selection['edge_ids']:
            raise QueryTargetError('未找到匹配道路，请提供更完整的道路名称或实际 Edge ID。')
        edge_ids = selection['edge_ids']
    if operation in {'road_details','lane_details'} and edge_ids and all(i in catalog.lanes for i in edge_ids) and not any(i in catalog.edges for i in edge_ids):
        lane_ids=list(dict.fromkeys([*lane_ids,*edge_ids]));edge_ids=[];operation='lane_details'
    if operation=='road_details' and lane_ids and not edge_ids:
        operation='lane_details'
    for kind,values,index in (('Edge',edge_ids,catalog.edges),('Lane',lane_ids,catalog.lanes)):
        unknown=[value for value in values if value not in index]
        if unknown:
            hints=[]
            for value in unknown[:3]:
                internal=':'+value
                if internal in catalog.all_edges:
                    hints.append(f'“{internal}”是路口内部连接编号，不等同于“{value}”。')
            examples=', '.join(list(index)[:8])
            raise QueryTargetError(f'当前路网不存在 {kind} ID：{", ".join(unknown[:8])}。'
                + ''.join(hints)+f'可用的实际 {kind} ID 例如：{examples}。请提供其中的完整编号。')
    return parameters.model_copy(update={'operation':operation,'edge_ids':edge_ids,'lane_ids':lane_ids})


async def execute_query(parameters, catalog=None, sumo_home=''):
    catalog = catalog or await asyncio.to_thread(NetworkCatalog, Path(parameters.source_file),
                                                 Path(parameters.osm_file) if parameters.osm_file else None)
    if parameters.name_overlay:
        catalog.apply_name_overlay(parameters.name_overlay)
    parameters=normalize_query_targets(parameters,catalog)
    operation = parameters.operation
    logger.info('Network query operation={} source_sha256={}', operation, catalog.summary()['source_sha256'])
    if operation == 'summary':
        return catalog.summary()
    if operation=='visualize':
        from .network_visualization import build_view
        from backend.skill_runtime.visualization_models import VisualizationParameters
        return await asyncio.to_thread(build_view,VisualizationParameters(source_file=parameters.source_file,
            osm_file=parameters.osm_file,name_overlay=parameters.name_overlay,
            operation='edges' if parameters.edge_ids else 'network',edge_ids=parameters.edge_ids,lane_ids=parameters.lane_ids))
    if operation in {'search_roads', 'road_details', 'lane_details', 'connections'}:
        edge_ids = parameters.edge_ids
        spatial = any(value is not None for value in (parameters.center_lon,parameters.center_lat,parameters.radius_m))
        if parameters.road_name or edge_ids or spatial:
            selection = await asyncio.to_thread(catalog.search_roads, parameters.road_name,
                edge_ids or None, parameters.center_lon, parameters.center_lat, parameters.radius_m,
                parameters.limit, parameters.offset)
            if operation == 'search_roads' or not selection['exact'] or selection['ambiguous']:
                return selection
            edge_ids = selection['edge_ids']
        if operation == 'search_roads':
            return await asyncio.to_thread(catalog.search_roads, limit=parameters.limit, offset=parameters.offset)
        if operation == 'road_details':
            result = await asyncio.to_thread(catalog.road_details, edge_ids)
        elif operation == 'lane_details':
            lane_ids = parameters.lane_ids or [lane.get('id') for eid in edge_ids
                for lane in catalog.edges[eid].findall('lane')]
            if not lane_ids:
                raise ValueError('请提供车道 ID 或要查询的道路。')
            result = await asyncio.to_thread(catalog.lane_details, lane_ids)
        else:
            result = await asyncio.to_thread(catalog.connections, parameters.junction_id, edge_ids or None)
    elif operation == 'search_junctions':
        return await asyncio.to_thread(catalog.search_junctions, parameters.junction_id or parameters.road_name,
                                       parameters.road_names or None, parameters.limit, parameters.offset)
    elif operation == 'compare':
        if not parameters.other_file:
            raise ValueError('请选择要对比的另一个路网。')
        other = await asyncio.to_thread(NetworkCatalog, Path(parameters.other_file))
        return await asyncio.to_thread(catalog.compare, other)
    else:
        from .validation import validate_network
        return await validate_network(Path(parameters.source_file), ['passenger'], sumo_home)
    result['matches'] = result.get('matches', [])[parameters.offset:parameters.offset + parameters.limit]
    return result


async def query_skill(parameters, output_dir, runtime, version, progress=None, **kwargs):
    return SkillResult({}, {'result': await execute_query(parameters, sumo_home=runtime.sumo_home),
                            'skill': 'network-query-skill', 'skill_version': version})
