"""Import a MyLight snapshot without extracting remote paths or executing its configuration."""
from hashlib import file_digest
from math import isfinite
import re
import shutil
from xml.etree import ElementTree as ET
from zipfile import ZipFile, BadZipFile

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, ValidationError

from backend.infrastructure.artifacts import file_sha256
from .metrics import Measurements
from .remote import MAX_BYTES
from .replay import config, write_xml


class Manifest(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    job_id: str
    algorithms: list[str]
    begin: int
    end: int
    replay_seed: int
    sumo_version: str = Field(min_length=1, max_length=80, pattern=r'^[\w .()+-]+$')
    elapsed_seconds: dict[str, NonNegativeFloat] = Field(default_factory=dict)


def replay(stream, path, lights, params):
    root = ET.parse(stream).getroot()
    if root.tag != 'additional':
        raise ValueError('回放文件缺少 additional 根节点。')
    clean = ET.Element('additional')
    seen = set()
    for logic in root:
        key = logic.get('id')
        if (logic.tag != 'tlLogic' or key not in lights or key in seen
                or logic.get('type') != 'static' or float(logic.get('offset','0')) != 0):
            raise ValueError('回放信号控制器重复、未知或时序偏移异常。')
        seen.add(key)
        width, programs = lights[key]
        program = 'mylight_replay'
        while program in programs:
            program += '_'
        local = ET.SubElement(clean, 'tlLogic', id=key, type='static', programID=program,
                              offset=str(params.begin))
        elapsed = 0
        for phase in logic:
            state = phase.get('state','')
            duration = float(phase.get('duration','0'))
            if (phase.tag != 'phase' or len(state) != width or not re.fullmatch('[rRyYgGuosOw]+',state)
                    or not isfinite(duration) or duration <= 0):
                raise ValueError('回放信号相位状态或持续时间无效。')
            elapsed += duration
            ET.SubElement(local, 'phase', duration=str(duration), state=state)
        if abs(elapsed - (params.end-params.begin)) > 0.0001:
            raise ValueError('回放信号时序未完整覆盖仿真时段。')
    if not seen or seen != lights.keys():
        raise ValueError('回放时序缺少路网中的信号控制器。')
    write_xml(clean, path)


def import_results(archive, job, params, files, allocate):
    lights = {}
    network = ET.parse(files['network'])
    greens = {}
    for logic in network.findall('tlLogic'):
        states = {p.get('state', '') for p in logic.findall('phase')}
        greens.setdefault(logic.get('id'), sum(bool(re.search('[Gg]', s)) and not re.search('[yY]', s)
                                                for s in states))
        width = len(logic.find('phase').get('state'))
        lights.setdefault(logic.get('id'), (width, set()))[1].add(logic.get('programID'))
    scenario = {'network':'network.net.xml', 'routes':'traffic.rou.xml'}
    if 'stops' in files:
        scenario['stops'] = 'stops.add.xml'
    expected = {'manifest.json', *('scenario/'+name for name in scenario.values())}
    replay_seed = params.seeds[0]
    for key in params.strategies:
        expected.update(f'{key}/{name}' for name in ('metrics.json','traffic.csv','trip.csv'))
        expected.update(f'{key}/seed_{replay_seed}/{key}.{ext}' for ext in ('tls.add.xml','sumocfg'))
    rows = []
    try:
        with ZipFile(archive) as z:
            entries = [e for e in z.infolist() if not e.is_dir()]
            if (len(entries) != len(expected) or {e.filename for e in entries} != expected
                    or any(not e.file_size for e in entries) or sum(e.file_size for e in entries)>MAX_BYTES
                    or any(e.file_size > 4*1024**2 for e in entries if e.filename.endswith('.json'))):
                raise ValueError('MyLight 结果文件列表或大小异常。')
            manifest = Manifest.model_validate_json(z.read('manifest.json'))
            if (manifest.job_id != job or manifest.algorithms != params.strategies
                    or (manifest.begin,manifest.end) != (params.begin,params.end)
                    or manifest.replay_seed != replay_seed
                    or not manifest.elapsed_seconds.keys() <= set(params.strategies)):
                raise ValueError('MyLight 返回的实验与提交参数不一致。')
            for role,name in scenario.items():
                with z.open('scenario/'+name) as src:
                    if file_digest(src,'sha256').hexdigest() != file_sha256(files[role]):
                        raise ValueError('MyLight 回传的场景与本次输入不一致。')
            extras = [files[k] for k in ('stops','poly') if k in files]
            for key in params.strategies:
                for item in ('metrics.json','traffic.csv','trip.csv'):
                    prefix, ext = item.split('.')
                    path = files[prefix+'_'+key] = allocate('signal_'+key+'_'+prefix, '.'+ext)
                    with z.open(key+'/'+item) as src, path.open('wb') as dst:
                        shutil.copyfileobj(src,dst)
                data = Measurements.model_validate_json(files['metrics_'+key].read_bytes())
                rows.append(data.row(key,params))
                tls = files['tls_'+key] = allocate('signal_'+key, '.tls.add.xml')
                with z.open(f'{key}/seed_{replay_seed}/{key}.tls.add.xml') as src:
                    replay(src,tls,lights,params)
                cfg = files['cfg_'+key] = allocate('signal_'+key,'.sumocfg')
                config(cfg,files['network'],files['routes'],[*extras,tls],params.begin,params.end,
                       manifest.replay_seed,files['standard'])
    except (BadZipFile, ET.ParseError, ValidationError) as exc:
        raise ValueError(f'MyLight 结果包、时序或指标格式无效（{type(exc).__name__}）。') from None
    scene = dict(lights=len(lights), roads=sum(e.get('function') != 'internal' for e in network.iterfind('edge')),
                 junctions=sum(j.get('type') != 'internal' for j in network.iterfind('junction')),
                 green_states=sum(greens.values()), multi_green=sum(n >= 2 for n in greens.values()),
                 vehicle=0, trip=0, flow=0)
    for _, element in ET.iterparse(files['routes']):
        if element.tag in ('vehicle','trip','flow'):
            scene[element.tag] += 1
        element.clear()
    return rows, manifest, scene
