"""Seven controlled entrypoints share validation, never infer success from a file alone."""
import asyncio,hashlib,random
from pathlib import Path
from backend.infrastructure.logging import logger
from backend.skill_runtime.output import OutputRun
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS, METHOD_LABELS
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
        logger.info('[车流准备] {}已通过源路网版本校验，时段 {} 至 {} 秒，车型 {}。',
                    METHOD_LABELS[parameters.method], parameters.begin, parameters.end, parameters.vehicle_class)
        generated,report=await BUILDERS[parameters.method](parameters,net,run,runtime,rng)
        if parameters.edge_csv:
            window = {key: report[key] for key in ('begin', 'end')}
            parameters = parameters.model_copy(update=window)
            run.content['parameters'].update(window)
        if progress:await progress('正在严格路由并检查所有车辆及 SUMO 加载')
        fields = {'input_records':'输入记录', 'mapped_records':'已映射记录', 'zones':'交通分区',
                  'matrix_vehicles':'矩阵车辆数', 'turn_relations':'转向关系', 'observations':'检测器观测',
                  'engine':'分配工具', 'input_vehicles':'轨迹车辆', 'origin':'起点', 'destination':'终点',
                  'expected_exact_count':'预期车辆', 'requested_departures':'计划发车'}
        detail = '，'.join(f'{v} {report[k]}' for k,v in fields.items() if k in report)
        logger.info('[需求生成] {}，正在核对每辆车的路线及 SUMO 加载结果。', detail or METHOD_LABELS[parameters.method])
        allow_empty=report.get('requested_departures')==0 or report.get('expected_exact_count')==0
        routes,count,validation=await route_and_validate(parameters,run,runtime,generated,allow_empty=allow_empty)
        if parameters.method == 'od_pair':
            report['requested_departures'] = count
        if parameters.method == 'random' and count != report['requested_departures']:
            raise ValueError('发布车辆数与已试跑的泊松样本不符')
        if parameters.method != 'random' and parameters.vehicle_count is not None and count!=parameters.vehicle_count:raise ValueError('实际车辆数与用户指定总数不符')
        if report.get('expected_exact_count') is not None and count!=report['expected_exact_count']:raise ValueError('数据记录或数量与生成车辆数不符')
        with routes.open('rb') as stream:
            checksum = (await asyncio.to_thread(hashlib.file_digest, stream, 'sha256')).hexdigest()
        metadata={**run.content,'demand_sha256':checksum,'skill':TRAFFIC_SKILLS[parameters.method],'skill_version':version,'status':'SUCCESS',
            'validated':True,'vehicle_count':count,'begin':parameters.begin,'end':parameters.end,'method':parameters.method,
            'arrival_process':('sumo_flow' if parameters.method == 'od_pair' else
                               'uniform_fixed_count' if parameters.method != 'random' and parameters.vehicle_count is not None
                               else parameters.arrival_process),
            'source_sha256':parameters.source_sha256,'validation':{**validation,**report},
            'artifacts':{'routes':routes.name}}
        run.finish(metadata)
        logger.info('[车流校验] {}共生成 {} 辆车，{}，SUMO 加载通过。',
                    METHOD_LABELS[parameters.method], count, '严格路由通过' if count else '无需路由')
        return SkillResult({'routes':routes,'metadata':run.manifest_path,'log':run.manifest_path},metadata)
    except (Exception,asyncio.CancelledError) as exc:
        run.fail(exc)
        raise
