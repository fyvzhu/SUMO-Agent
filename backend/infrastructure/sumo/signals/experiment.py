import asyncio
import shutil
import json
from hashlib import sha256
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
from ..process_runner import run_process
from ..traffic_calibration import read_checked_payload, write_cache
from ..traffic_common import load_sumo_lib
from .controllers import REGISTRY, greens
from .metrics import summarize
from .reports import report
from .runner import config, run_seed, write_xml, verify_replay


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


async def experiment(params, output_dir, runtime, version, progress, *, cache=None, **options):
    run = OutputRun(output_dir, **options)
    def allocate(name, ext):
        return run.reserve(ext, name) if options.get('allow_existing_output') else run.named(name+ext)
    try:
        load_sumo_lib(runtime)
        binary = find_binary('sumo',runtime.sumo_home)
        files = await asyncio.to_thread(sources,params,allocate)
        extras = [files[k] for k in ('stops','poly') if k in files]
        sumo_version = (await run_process([str(binary),'--version'])).splitlines()[0]
        inputs = [params.source_sha256,params.demand_sha256,*[file_sha256(p) for p in extras]]
        rows = []
        reused = 0
        total = len(params.strategies)*len(params.seeds)
        for key in params.strategies:
            replay = files[key+'_tls'] = allocate(key,'.tls.add.xml')
            for i,seed in enumerate(params.seeds):
                await run.notify(f'{REGISTRY[key].label} · seed {seed} · {len(rows)+1}/{total}',progress)
                logger.info('[信号实验] 策略={} 种子={} 时段={}-{}',key,seed,params.begin,params.end)
                if i == 0:
                    cfg = files[key] = allocate(key,'.sumocfg')
                    config(cfg,files['network'],files['routes'],[*extras,replay],params.begin,params.end,
                           seed,files['standard'])
                # Statistics and baseline selection do not change a simulation.
                fingerprint = [inputs,version,sumo_version,params.begin,params.end,key,REGISTRY[key].version,seed]
                digest = sha256(json.dumps(fingerprint).encode()).hexdigest()
                saved = read_checked_payload(cache,digest)
                if saved and (i or saved.get('program')):
                    if not i:
                        replay.write_text(saved['program'],encoding='utf8')
                    rows.append(saved['row'])
                    reused += 1
                    logger.info('[信号实验] 复用当前会话已核验结果 {} seed={}',key,seed)
                    continue
                for attempt in range(2):
                    try:
                        row = await run_seed(binary,files,params,key,seed,None if i else replay)
                        if i == 0:
                            await verify_replay(binary,cfg)
                        break
                    except RuntimeError as exc:
                        if attempt:
                            raise
                        logger.warning('[信号实验] 仅重试当前仿真 {} {} 原因 {}',key,seed,exc)
                if cache:
                    try:
                        write_cache(cache,digest,dict(row=row,program=None if i else replay.read_text(encoding='utf8')))
                    except OSError as exc:
                        logger.warning('[信号实验] 无法保存断点 {}',exc)
                rows.append(row)
                logger.info('[信号实验] {} 结果 {}',key,row)
        await run.notify('汇总指标与生成报告',progress)
        programs = {}
        for logic in ET.parse(files['network']).findall('tlLogic'):
            programs.setdefault(logic.get('id'),logic)
        switchable = sum(sum(greens(p.get('state')) for p in logic.findall('phase'))>=2
                         for logic in programs.values())
        info = dict(params.model_dump(exclude={'source_file','demand_file','stops_file','poly_file'}),
                    lights=len(programs), switchable=switchable,
                    summary=summarize(rows,params.baseline), version=version, sumo_version=sumo_version,
                    reused=reused,
                    controllers={k:REGISTRY[k].version for k in params.strategies})
        for role,name in dict(by_seed='metrics_by_seed.csv',summary='metrics_summary.csv',
                              experiment='experiment.json',chart='signal_control_metrics.png',
                              report_pdf='report.pdf',report_md='report.md').items():
            stem,extension = name.split('.',1)
            files[role] = allocate(stem,'.'+extension)
        await asyncio.to_thread(report,files,info,rows)
        metadata = dict(run.content,status='SUCCESS',network_type='experiment',experiment=info,
                        validated=True,validation=dict(status='pass',runs=len(rows),replays=len(params.strategies)),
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
