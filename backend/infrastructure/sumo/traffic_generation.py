"""Seven controlled entrypoints share validation, never infer success from a file alone."""
import asyncio,hashlib,random
from pathlib import Path
from backend.infrastructure.logging import logger
from backend.skill_runtime.output import OutputRun
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
from .traffic_common import route_and_validate,load_sumo_lib

async def generate_traffic(parameters,output_dir,runtime,version,progress=None,**options):
    parameters.validate_complete()
    data=await asyncio.to_thread(Path(parameters.source_file).read_bytes)
    if hashlib.sha256(data).hexdigest()!=parameters.source_sha256:raise ValueError('源路网版本已改变，请重新确认车流生成')
    run=OutputRun(output_dir,**options)
    run.content.update(parameters={k:v for k,v in parameters.model_dump(mode='json').items() if k not in {'source_file','input_files'}},
        input_sha256={role:hashlib.sha256(Path(file).read_bytes()).hexdigest() for role,file in parameters.input_files.items()})
    run.save()
    try:
        sumolib=load_sumo_lib(runtime)
        net=await asyncio.to_thread(sumolib.net.readNet,parameters.source_file)
        rng=random.Random(parameters.seed)
        from .traffic_methods import BUILDERS
        if progress:await progress('正在检查车流输入并生成出发与路线需求')
        generated,report=await BUILDERS[parameters.method](parameters,net,run,runtime,rng)
        if progress:await progress('正在严格路由并检查所有车辆及 SUMO 加载')
        allow_empty=report.get('requested_departures')==0 or report.get('expected_exact_count')==0
        routes,count,validation=await route_and_validate(parameters,run,runtime,generated,allow_empty=allow_empty)
        if parameters.vehicle_count is not None and count!=parameters.vehicle_count:raise ValueError('实际车辆数与用户指定总数不符')
        if report.get('expected_exact_count') is not None and count!=report['expected_exact_count']:raise ValueError('数据记录或数量与生成车辆数不符')
        metadata={**run.content,'skill':TRAFFIC_SKILLS[parameters.method],'skill_version':version,'status':'SUCCESS',
            'validated':True,'vehicle_count':count,'begin':parameters.begin,'end':parameters.end,'method':parameters.method,
            'arrival_process':('uniform_fixed_count' if parameters.vehicle_count is not None else parameters.arrival_process),
            'source_sha256':parameters.source_sha256,'validation':{**validation,**report},
            'artifacts':{'routes':routes.name}}
        run.finish(metadata)
        logger.info('Traffic complete method={} vehicles={} source_sha256={}',parameters.method,count,parameters.source_sha256)
        return SkillResult({'routes':routes,'metadata':run.manifest_path,'log':run.manifest_path},metadata)
    except (Exception,asyncio.CancelledError) as exc:
        logger.exception('Traffic failed method={}',parameters.method);run.fail(exc);raise
