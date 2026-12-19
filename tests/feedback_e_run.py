"""Resolve remaining evidence/contract conflicts, execute in separate interpreter, verify/replan once."""
import feedback_e as proto
from feedback_e import *
from unicodedata import normalize


def compact(s):
    return re.sub(r'\s+', '', normalize('NFKC',s)).casefold()


def refined(obj, refs, users):
    quote = obj.get('goal_evidence','')
    needs = obj.get('needs',[])
    if all(category_only(u.replace('区域文件','文件')) for u in users):
        if obj['ask'] and 'goal' in needs:
            return ''
        return ('仅有任务类别，没有具体意图。禁止提交、预选操作或代定默认值。'
                '本轮只生成一个询问具体操作选择的自然语言问题。tool留空，needs填["goal"]。')
    if quote and not category_only(quote) and any(compact(quote) in compact(u) for u in users):
        # Check the contract on the validated quote without changing the recorded user utterance.
        issue = gate(obj,refs,users+[quote])
        if issue.startswith('当前提案'):
            return ('操作及文件已满足工具契约。逐项对照用户证据。除非存在具体矛盾，不得询问可选项、'
                    '确认已给数值或索要其他操作的数据，返回空ask和空needs。')
        return issue
    if 'goal' in needs and obj['ask']:
        return ''
    return '目标引文无效。仅从用户消息中逐字复制一段表明具体操作的短语，不包含参数或助手的话。缺少具体操作就向用户澄清。'


def audit_issue(rec):
    obj = last(rec)
    if not obj.get('goal_evidence') and not obj.get('ask') and not obj.get('tool'):
        return rec['steps'][-1]['issue'] or '决策缺失'
    users = [s['user'] for s in rec['steps'] if not s['internal']]
    return refined(obj, rec['refs'], users)


async def repair(llm,rec,case,issue):
    start=time.monotonic()
    rec.pop('error',None)
    try:
        if issue:
            await interact(llm,rec,case,issue,True)
        elif last(rec)['ask'] and turns_used(rec)<7 and not rec['steps'][-1].get('asked'):
            rec['steps'][-1]['asked']=True
            reply=respond_to(case,rec,last(rec)['ask'])
            if reply:
                await interact(llm,rec,case,expose(reply,rec['refs']))
        if audit_issue(rec) and not last(rec)['ask']:
            rec['error']='gate_blocked'
    except Exception as e:
        rec['error']=type(e).__name__
    rec.update(complete=not pending_after(case,rec),elapsed=rec['elapsed']+round(time.monotonic()-start,2))


async def advance(llm,sem,src,case,final):
    async with sem:
        rec=load(src)
        if final:
            result=load(RUN/'run_E1'/src.name)
            if result['invoked'] and result['issue']:
                before=last(rec)
                await repair(llm,rec,case,'试执行失败或结果与请求不符。'+result['issue'])
                if last(rec)==before:
                    save(RUN/'run_E'/src.name,result)
            else:
                save(RUN/'run_E'/src.name,result)
        elif rec['steps'] and rec.get('error') in (None,'gate_blocked'):
            issue=audit_issue(rec)
            if issue or rec['steps'][-1]['issue']:
                rec['recheck']=issue or 'normalized'
                await repair(llm,rec,case,issue)
        save(RUN/('E' if final else 'E1')/src.name,rec)


async def main():
    # In this interpreter all new model decisions use the revised gate.
    proto.gate=refined
    llm=client()
    sem=asyncio.Semaphore(10)
    cases=matrix()
    total=6*len(cases)
    active={}
    while True:
        for source,dep,dest in [('E1','run_E1','E'),('E0','E0','E1')]:
            for item in (RUN/dep).glob('*.json'):
                target=RUN/dest/item.name
                if target.exists() or target in active:
                    continue
                case=cases[item.stem.rsplit('-',1)[0]]
                active[target]=asyncio.create_task(advance(llm,sem,RUN/source/item.name,case,dest=='E'))
        if active:
            await asyncio.wait(active.values(),timeout=1,return_when=asyncio.FIRST_COMPLETED)
            for path,task in list(active.items()):
                if task.done():
                    task.result()
                    del active[path]
        elif len(list((RUN/'E').glob('*.json')))==total:
            break
        else:
            await asyncio.sleep(1)


async def sandbox():
    runtime=SkillRuntime(SKILLS,traffic_cache_root=RUN/'cache')
    total=6*len(matrix())
    with patch.object(rn.httpx,'AsyncClient',lambda *a,**kw:REAL_ASYNC_CLIENT(
            *a,transport=httpx.MockTransport(respond),**kw)):
        while True:
            todo=[]
            for arm in ('E','E1'):
                for item in (RUN/arm).glob('*.json'):
                    dest=RUN/('run_'+arm)/item.name
                    if not dest.exists():
                        todo.append((item,dest))
            if todo:
                await asyncio.gather(*(execute(runtime,*pair) for pair in todo[:4]))
            elif len(list((RUN/'run_E').glob('*.json')))==total:
                break
            else:
                await asyncio.sleep(1)


if __name__=='__main__':
    for folder in ['E1','E','run_E1','run_E']:
        (RUN/folder).mkdir(exist_ok=True)
    asyncio.run(sandbox() if 'worker' in sys.argv else main())
