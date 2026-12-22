"""Trusted sandbox for all four arms. Never receives a reference answer."""
from feedback_dialog import *
from clarify_execute import (bind, SkillRuntime, rn, patch, httpx, REAL_ASYNC_CLIENT,
                             respond, uuid)
from backend.skill_runtime.traffic_models import allowed_roles
from xml.etree import ElementTree as XML
from pydantic import ValidationError

FIELDS = set("""nx ny road_length_m lanes area_mode location center_lon center_lat radius_km
bbox operation method road_name edge_ids junction_id road_names lane_ids speed_kmh num_lanes allow
disallow keep_edge_ids connections crop_edge_ids new_edge junction_ids traffic_level vehicle_count
rate_vph origin destination via_edge_ids crs engine begin end vehicle_class seed interval road
vehicle_id approach direction count factor vehicle_mix percentage""".split())

REQUIRED = {
    'q.search_roads':'road_name', 'q.road_details':'edge_ids', 'q.connections':'edge_ids',
    'q.lane_details':'lane_ids', 'q.search_junctions':'junction_id|road_names',
    'draw.edges':'edge_ids', 'draw.junctions':'junction_ids', 'draw.connections':'edge_ids',
    'stat.edge_usage':'road', 'stat.vehicle_route':'vehicle_id', 'stat.turn_ratio':'junction_id approach',
    'stat.time_distribution':'interval', 'change.reroute':'road percentage',
    'change.scale_global':'factor', 'change.scale_local':'factor road',
    'change.redistribute_vehicle_mix':'vehicle_mix', 'change.adjust_vehicles':'direction count vehicle_class',
    'change.adjust_od':'direction origin destination count begin end vehicle_class',
    'gen.random':'traffic_level|vehicle_count|rate_vph',
}

def resources(obj, refs):
    s, tool = obj['skill'], obj['tool']
    needed = set() if s in (R,S) else {'source_file'}
    if s in (TE,TQ):
        needed.add('demand_file')
    if tool in ('polygon','od_extent','taz_extent'):
        needed.add('area')
    if tool in ('q.compare','draw.diff'):
        needed.add('other_file')
    allowed = needed.copy()
    if s == TRAFFIC_SKILL:
        method = tool.split('.')[-1]
        if obj['params'].get('method') != method:
            raise ValueError('车流方法与所选操作不一致')
        needed.update(REQUIRED_ROLES[method])
        allowed.update(allowed_roles(method))
    files, errors = {}, []
    for role, token in obj['files'].items():
        if role not in allowed or not isinstance(token,str) or token not in refs:
            errors.append(f'{role} 角色不适用或引用未提供')
            continue
        name = refs[token]
        if (DATA/name).resolve().parent != DATA.resolve() or not (DATA/name).is_file():
            raise ValueError('无权使用该文件')
        suff = {'source_file':'.net.xml','other_file':'.net.xml',
                'demand_file':'.rou.xml','route_pool':'.rou.xml'}.get(role)
        if suff and not name.endswith(suff):
            errors.append(role+' 需要 '+suff)
            continue
        if role=='counts':
            with (DATA/name).open(encoding='utf-8-sig') as fp:
                header = fp.readline().lower()
            if 'detector' in header:
                needed.add('detectors')
        files[role] = name
    if obj['params'].get('engine')=='dfrouter':
        needed.add('detectors')
    if needed-files.keys():
        errors.append('缺少文件角色 '+','.join(sorted(needed-files.keys())))
    if errors:
        raise ValueError('。'.join(errors))
    return files

def check(obj, refs):
    """Only inspect proposed action, actual file handles and registry contracts."""
    if obj.get('tool') not in tools:
        raise ValueError('尚未选择有效操作')
    s, a = obj['skill'], obj['params']
    if set(a)-FIELDS:
        raise ValueError('不接受字段 '+','.join(sorted(set(a)-FIELDS)))
    files = resources(obj, refs)
    required = REQUIRED.get(obj['tool'],'')
    if obj['tool']=='gen.od_pair' and 'edge_od' not in files:
        required = 'origin destination vehicle_count|rate_vph'
    missing = [item for item in required.split() if not any(
        a.get(z) not in (None,'',[]) for z in item.split('|'))]
    if missing:
        raise ValueError('缺少业务参数 '+' '.join(missing))
    p = bind(s, a, files)
    parsed = REG.get(s).parameter_model.model_validate(p)
    if hasattr(parsed,'validate_complete'):
        parsed.validate_complete()
    for k,maximum in dict(nx=10,ny=10,count=1000,vehicle_count=1000,rate_vph=5000,
                          end=7200,factor=5,num_lanes=10).items():
        if a.get(k) is not None and float(a[k])>maximum:
            raise ValueError('超过测试环境的资源额度 '+k)
    return p

def diagnostic(exc):
    if isinstance(exc, ValidationError):
        return ' / '.join(str(e['loc'])+e['msg'] for e in exc.errors())[:300]
    return type(exc).__name__+' '+str(exc).replace(str(DATA),'inputs').replace(str(RUN),'test')[:300]

def execution_check(obj, result):
    """Independent of the scenario key. Check returned facts against the requested action."""
    s, a, meta = obj['skill'], obj['params'], result.metadata
    if s in (V,NQ):
        facts = meta.get('result',{})
        if not facts:
            return '没有查询结果'
        if s==V and not facts.get('edges'):
            return '没有绘图数据'
        if s==NQ and a['operation']=='validate' and facts.get('sumo_load',{}).get('status')!='pass':
            return 'SUMO 加载检查未通过'
        return ''
    if s==TQ:
        return '' if meta.get('text') and meta.get('chart') else '缺少车流结果或图表'
    if meta.get('status')!='SUCCESS':
        return '执行状态异常 '+str(meta.get('status'))
    validation = meta['validation']
    if s in (R,S,NE):
        if validation['sumo_load']['status']!='pass':
            return '路网未通过加载'
        root = XML.parse(result.artifacts['network'])
        if not root.findall('edge'):
            return '输出路网无道路'
    else:
        n = len(XML.parse(result.artifacts['routes']).findall('vehicle'))
        if not meta['validated'] or validation['sumo_load']!='pass' or not n or n!=meta['vehicle_count']:
            return '车流加载或产物数量未通过验证'
        if a.get('traffic_level') and validation.get('achieved_level')!=a['traffic_level']:
            return '目标强度未达到，实测 '+str(validation.get('achieved_level'))
        if a.get('operation') in ('adjust_vehicles','adjust_od') and meta['edit_result']['changed_count']!=a['count']:
            return '实际增减数量不符'
    return ''

async def execute(runtime, source, dest):
    rec = load(source)
    out = dict(key=rec['key'], invoked=False, issue='')
    try:
        if rec.get('error') or not rec['steps']:
            out['issue'] = rec.get('error','无决策')
        else:
            obj = rec['steps'][-1]['reply']
            if obj['ask']:
                out['issue'] = '尚在询问'
            else:
                p = check(obj, rec['refs'])
                s = obj['skill']
                directory = None if REG.get(s).read_only else RUN/'out'/uuid.uuid4().hex[:12]
                out['invoked'] = True
                result = await runtime.invoke(s, p, directory)
                out.update(metadata=result.metadata, artifacts={k:str(z) for k,z in result.artifacts.items()})
                out['issue'] = execution_check(obj, result)
    except Exception as exc:
        out['issue'] = diagnostic(exc)
    save(dest, out)

async def worker():
    runtime = SkillRuntime(SKILLS,traffic_cache_root=RUN/'cache')
    arms = ('A','B','C','D0','D')
    for arm in arms:
        (RUN/('run_'+arm)).mkdir(exist_ok=True)
    expected = 6*len(matrix())
    jobs = set()
    # Only this separate interpreter replaces HTTP for network download fixtures.
    with patch.object(rn.httpx,'AsyncClient',lambda *a,**kw:REAL_ASYNC_CLIENT(
            *a,transport=httpx.MockTransport(respond),**kw)):
        while True:
            todo = []
            for arm in reversed(arms):
                for path in (RUN/arm).glob('*.json'):
                    if path in jobs:
                        continue
                    dest = RUN/('run_'+arm)/path.name
                    jobs.add(path)
                    if not dest.exists():
                        todo.append(execute(runtime, path, dest))
                    if len(todo)>=5:
                        break
                if len(todo)>=5:
                    break
            if todo:
                await asyncio.gather(*todo)
                print(len(jobs),flush=True)
            elif len(jobs)==expected*len(arms):
                break
            else:
                await asyncio.sleep(1)

if __name__=='__main__':
    asyncio.run(worker())
