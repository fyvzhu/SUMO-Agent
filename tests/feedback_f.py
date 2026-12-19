"""Fresh run. Same model, testers and limits. Validate goal provenance by turn, not verbatim punctuation."""
import feedback_e as driver
from feedback_e import *

PROMPT_F = ENHANCED + """
再返回 goal_evidence（表明具体操作的用户轮次编号字符串，从1开始，未定为空字符串）、needs（仍缺的字段数组，目标未定含goal，齐全为[]）。rewrite只简述操作，不含文件或引号。
先区别大类与具体操作。只给大类或文件时，不要推断默认操作，主动问具体希望完成什么，并给出少数相关可选方向。具体意图已明时，按实际任务与工具约束检查已知事实。结合用户原话和文件观察保留所有给出的参数与引用，明确的ID无需再确认，单位自行换算。缺项时保持完整提案，只问必要信息，不问默认项。
已给文件的表头或XML根元素可用于判断角色，分区文件与矩阵是不同文件。检测器计数按edge_id不需位置映射，detector_id与count组合用默认引擎加映射，原生分钟格式才用dfrouter。乘用车为passenger。
收到诊断先核对真实证据，分析需要改参数、重选工具还是向用户澄清。必须返回完整新决策，保持用户原始目标。"""


def screen(obj,refs,users, *, strict=True):
    ask=obj['ask']
    needs=obj.get('needs', [])
    label='仅有类别。先向用户提问以确定具体任务，needs包含goal，不要直接执行。'
    generic=[category_only(u.replace('区域文件','文件')) for u in users]
    if all(generic):
        return '' if ask and ('goal' in needs or not strict) else label
    if not ask and strict:
        evidence=obj['goal_evidence']
        if not evidence.isdecimal() or not 1<=int(evidence)<=len(users) or generic[int(evidence)-1]:
            return '请在goal_evidence填写明确了具体操作的用户轮次编号字符串。只有大类时请询问具体需求。'
    elif 'goal' in needs and not obj['tool']:
        return ''
    files=obj['files']
    if obj['tool']=='gen.taz_od' and files.get('zones') and files.get('zones')==files.get('od_matrix'):
        return '分区边界与矩阵不能复用同一份文件。请按内容区分并询问缺少的文件。'
    if obj['tool']=='gen.detector':
        token=files.get('counts')
        if isinstance(token,str) and token in refs:
            header=describe(refs[token])[0].get('header','').lower().split(',')
            if 'count' in header and obj['params'].get('engine')=='dfrouter':
                return '计数表不属于原生分钟格式，移除engine选择，按列名确定是否需要映射。'
            if 'edge_id' in header and 'detector_id' not in header:
                if 'detectors' in files or 'detectors' in needs or '映射' in ask:
                    return '已从edge_id列确定按道路计数，移除detectors，不需要询问映射。只核对其他必需文件。'
        if 'route_pool' not in files and any(re.search('提供的?候选|使用候选',u) for u in users):
            return '' if ask else '需要用户指定的候选路线文件。'
    try:
        check(obj,refs)
    except Exception as e:
        return '' if ask else diagnostic(e)
    if ask or (needs and strict):
        return '所选工具必填参数已齐。根据文件观察和用户原话检查提问必要性。不存在具体歧义就清空ask与needs。'
    return ''


async def one(llm,sem,key,case,v,arm='F',resume=None):
    name=f'{key}-{v}.json'
    async with sem:
        if not (RUN/(arm+'0')/name).exists():
            rec=dict(key=key,v=v,model=get_llm().model_name,refs={},steps=[],sent=[],tokens=0)
            start=time.monotonic()
            try:
                if resume:
                    rec = load(RUN/'F0'/name)
                    await resume(llm,rec,case,name)
                else:
                    await interact(llm,rec,case,expose(initial(case,v)[0],rec['refs']))
            except Exception as e:
                rec['error']=type(e).__name__
            rec.update(complete=not pending_after(case,rec),elapsed=rec.get('elapsed',0)+time.monotonic()-start)
            save(RUN/(arm+'0')/name,rec)
    while not (RUN/('run_'+arm+'0')/name).exists():
        await asyncio.sleep(2)
    if (RUN/arm/name).exists():
        return
    rec=load(RUN/(arm+'0')/name)
    out=load(RUN/('run_'+arm+'0')/name)
    if out['invoked'] and out['issue']:
        before=last(rec)
        async with sem:
            try:
                await interact(llm,rec,case,'试执行或结果核验失败。'+out['issue'],True)
            except Exception as e:
                rec['error']=type(e).__name__
        rec.update(complete=not pending_after(case,rec))
        if last(rec)==before:
            save(RUN/('run_'+arm)/name,out)
    else:
        save(RUN/('run_'+arm)/name,out)
    save(RUN/arm/name,rec)


async def run_f(arm='F',prompt=PROMPT_F,checker=screen,require_aux=True):
    driver.PROMPT_E=prompt
    driver.gate=checker
    driver.require_auxiliary=require_aux
    (RUN/f'prompt_{arm}.txt').write_text(prompt,encoding='utf8')
    llm=client()
    sem=asyncio.Semaphore(20)
    jobs=[(k,c,v) for k,c in matrix().items() for v in range(1,7)]
    random.Random(2912).shuffle(jobs)
    await asyncio.gather(*(one(llm,sem,*job,arm=arm) for job in jobs))


async def worker_f(arm='F'):
    rt=SkillRuntime(SKILLS,traffic_cache_root=RUN/'cache')
    total=6*len(matrix())
    with patch.object(rn.httpx,'AsyncClient',lambda *a,**kw:REAL_ASYNC_CLIENT(
            *a,transport=httpx.MockTransport(respond),**kw)):
        while len(list((RUN/('run_'+arm)).glob('*.json')))<total:
            tasks=[]
            for a in (arm,arm+'0'):
                for path in (RUN/a).glob('*.json'):
                    dest=RUN/('run_'+a)/path.name
                    if not dest.exists():
                        tasks.append((path,dest))
            if tasks:
                await asyncio.gather(*(execute(rt,*pair) for pair in tasks[:4]))
            else:
                await asyncio.sleep(1)


if __name__=='__main__':
    for a in ('F0','F','run_F0','run_F'):
        (RUN/a).mkdir(exist_ok=True)
    asyncio.run(worker_f() if 'worker' in sys.argv else run_f())
