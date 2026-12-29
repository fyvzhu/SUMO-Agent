import asyncio
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from xml.etree import ElementTree as ET

from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.logging import logger
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.output import OutputRun
from ..environment import find_binary
from .remote import catalog, evaluate
from .results import import_results
from .metrics import compare, ranking_text
from .reports import report
from .replay import config, write_xml


def sources(params, allocate):
    files = {}
    for kind, file, suffix, expected in (
        ('network',params.source_file,'.net.xml',params.source_sha256),
        ('routes',params.demand_file,'.rou.xml',params.demand_sha256),
        ('stops',params.stops_file,'.add.xml',None),
        ('poly',params.poly_file,'.poly.xml',None),
    ):
        if file:
            target = allocate('traffic' if kind=='routes' else kind,suffix)
            shutil.copyfile(file,target)
            if expected and file_sha256(target)!=expected:
                raise ValueError('输入文件已变化，请重新确认。')
            files[kind] = target
    for mode, scheme in [('standard','standard'),('real_world','real world')]:
        root = ET.Element('viewsettings')
        ET.SubElement(root,'scheme',name=scheme)
        ET.SubElement(root,'delay',value='60')
        files[mode] = allocate(mode,'.gui.xml')
        write_xml(root, files[mode])
    return files


async def prepare(func, *args):
    # Finish disk writes before OutputRun removes the temporary tree on cancellation.
    work = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.gather(work, return_exceptions=True)
        raise


async def experiment(params, output_dir, runtime, version, progress, **options):
    run = OutputRun(output_dir, **options)
    counts = dict.fromkeys(params.strategies, 0)
    messages = []

    def allocate(name, ext):
        return run.reserve(ext, name) if options.get('allow_existing_output') else run.named(name+ext)

    async def notify(message):
        messages.append(message)
        logger.info('[信号实验] {}', message)
        await run.notify(dict(message=message, messages=messages[-8:], completed=sum(counts.values()),
                              total=len(counts)*len(params.seeds), per_algorithm=len(params.seeds),
                              counts=counts.copy(), labels=labels), progress)

    try:
        available = await catalog()
        if any(k not in available for k in counts):
            raise ValueError('所选策略已下线，请重新选择。')
        labels = {k:available[k].name for k in counts}
        await notify('已连接 MyLight，准备本次场景。')
        files = await prepare(sources, params, allocate)
        archive = run.work/'results.zip'
        job, timing = await evaluate(params, files, archive, counts, notify)
        await notify('下载完成，正在核对场景、种子和信号时序。')
        rows, manifest, scene = await prepare(import_results, archive, job, params, files, allocate)
        timing['algorithm_seconds'] = manifest.elapsed_seconds
        logger.info('[MyLight] job={} 各算法服务端运行秒数={}', job, manifest.elapsed_seconds)
        summary, best = compare(rows, params.baseline, params.primary, scene['multi_green'])
        info = dict(params.model_dump(exclude={'objective','source_file','demand_file','stops_file','poly_file'}),
                    lights=scene['lights'], scene=scene, labels=labels, kinds={k:available[k].kind for k in counts},
                    timing=timing, replay_seed=manifest.replay_seed,
                    summary=summary, best_by_metric=best, version=version, sumo_version=manifest.sumo_version)
        info['ranking'] = ranking_text(info)
        logger.info('[信号实验] job={} seed={} 主指标={} 最优策略={}', job, manifest.replay_seed,
                    params.primary, best[params.primary])
        await notify('正在生成对比图和分析报告。')
        for role,name in dict(by_seed='metrics_by_seed.csv',summary='metrics_summary.csv',
                              experiment='experiment.json',chart='signal_control_metrics.png',
                              report_pdf='report.pdf',report_md='report.md').items():
            stem,extension = name.split('.',1)
            files[role] = allocate(stem,'.'+extension)
        from backend.agent.signal_report import analyze
        analysis = await analyze(info, params.objective)
        info['analysis'] = {k:analysis[k] for k in ('status','chat','missing')}
        await prepare(report,files,info,rows,analysis)
        metadata = dict(run.content,status='SUCCESS',network_type='experiment',experiment=info,
                        validated=True,validation=dict(status='pass',runs=len(rows),snapshots=len(params.strategies)),
                        hashes={k:file_sha256(v) for k,v in files.items()},
                        artifacts={k:v.name for k,v in files.items()})
        run.finish(metadata)
        return SkillResult({**{k:run.directory/v.name for k,v in files.items()},
                            'metadata':run.manifest_path,'log':run.manifest_path}, metadata)
    except BaseException as exc:
        run.fail(exc)
        raise


def launch(binary, cfg, settings, temporary=None):
    process = subprocess.Popen([str(binary),'-c',str(cfg),'--gui-settings-file',str(settings),'--start'],
                               cwd=cfg.parent,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    logger.info('[SUMO 回放] 已启动 pid={}',process.pid)
    def monitor():
        try:
            _, err = process.communicate()
            if process.returncode:
                logger.warning('[SUMO 回放] 退出码={} {}',process.returncode,err[-500:].decode('utf8','replace'))
            else:
                logger.info('[SUMO 回放] 窗口已关闭 pid={}',process.pid)
        finally:
            if temporary:
                temporary.cleanup()
    threading.Thread(target=monitor,daemon=True).start()
    return process


async def preview(params, output_dir, runtime, version, progress):
    temp = tempfile.TemporaryDirectory(prefix='sumo-preview-')
    try:
        work = Path(temp.name)
        files = sources(params, lambda key, ext:work/(key+ext))
        cfg = work/'preview.sumocfg'
        config(cfg,files['network'],files['routes'],[files[k] for k in ('stops','poly') if k in files],
               params.begin,params.end,42)
        launch(find_binary('sumo-gui',runtime.sumo_home),cfg,files[params.display_mode],temp)
        return SkillResult({},dict(text='已启动 SUMO 仿真窗口，可关闭窗口结束预览。'))
    except BaseException:
        temp.cleanup()
        raise
