"""Run only on server-resolved sources with the exact revisions shown to the user."""
import asyncio
import shutil
from tempfile import TemporaryDirectory
from pathlib import Path

from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.logging import logger
from backend.skill_runtime.demand_models import DemandSources
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.output import OutputRun
from .traffic_catalog import load_catalog


class SourceMismatch(ValueError):
    """A replacement input is needed; preserve the user's operation."""


async def checked_catalog(parameters: DemandSources, runtime):
    try:
        catalog = await load_catalog(parameters.source_file, parameters.demand_file, runtime)
    except ValueError as exc:
        raise SourceMismatch(str(exc)) from exc
    if (catalog.network_sha256, catalog.demand_sha256) != (parameters.source_sha256, parameters.demand_sha256):
        raise SourceMismatch('路网或车流文件版本已变化，请重新核对。')
    return catalog


async def query_skill(parameters, output_dir, runtime, version, progress, **kwargs):
    from .traffic_query import query_demand
    catalog = await checked_catalog(parameters, runtime)
    result = await asyncio.to_thread(query_demand, catalog, parameters.options())
    logger.info('[车流查询] 完成 {} 查询，共统计 {} 辆计划车辆，图表类型为 {}。',
                parameters.operation, len(catalog.vehicles), (result["chart"] or {}).get("kind", "无"))
    return SkillResult({}, result)


def _publish(run, source):
    target = run.directory / f'edited_traffic_{run.stamp}.rou.xml'
    with source.open('rb') as data, target.open('xb') as dest:
        shutil.copyfileobj(data, dest)
    return target, file_sha256(target)


async def edit_skill(parameters, output_dir, runtime, version, progress, **kwargs):
    from .traffic_edit import edit_demand
    catalog = await checked_catalog(parameters, runtime)
    run = OutputRun(output_dir, **kwargs)
    try:
        if progress:
            await progress('正在修改车流并核对车型权限、车辆路线及实际修改范围')
        with TemporaryDirectory(prefix='demand-edit-') as tmp:
            staged = Path(tmp) / 'validated.rou.xml'
            report = await edit_demand(catalog, parameters.options(), staged, runtime)
            await asyncio.to_thread(catalog.check_sources)
            target, digest = _publish(run, staged)
        metadata = {
            **run.content, 'skill':'traffic-edit-skill', 'skill_version':version, 'method':'edit',
            'status':'SUCCESS', 'validated':True, 'source_sha256':catalog.network_sha256,
            'source_demand_id':parameters.demand_id, 'source_demand_sha256':catalog.demand_sha256,
            'demand_sha256':digest, 'operation':parameters.operation, 'edit_result':report,
            'begin': report.get('begin'), 'end': report.get('end'),
            'vehicle_count':report['vehicle_count'], 'artifacts':{'routes':target.name},
            'validation':{'sumo_load':'pass','simulation_executed':False},
        }
        run.finish(metadata)
        logger.info('[车流发布] {} 已完成，原有 {} 辆，修改后 {} 辆，保留源文件。',
                    parameters.operation, len(catalog.vehicles), report['vehicle_count'])
        return SkillResult({'routes':target,'metadata':run.manifest_path,'log':run.manifest_path}, metadata)
    except (Exception, asyncio.CancelledError) as exc:
        run.fail(exc)
        raise
