"""Paired C and D interventions. Decisions never receive gold, scenario ID or simulator state."""
from feedback_execute import *
from shutil import copyfile

REVIEW = ENHANCED + """
你负责独立复核。仅用户原话是需求依据，旧提案、重述、助手示例都可能有误。只输出一份修正后的完整 JSON。
先判断用户是否已明确具体目标。“查询、修改、生成、画图”等大类本身不足以推断用户的具体操作，即使给出文件也不能猜测。需要时询问具体希望做什么。目标清楚后重选适用工具，核对单位、方向、标识、已给文件和条件必填项。不得无依据填入数字或文件。核对车道和道路，转单向时 edge_ids 含原双向、keep_edge_ids 只放保留方向。不要以执行失败为由擅改用户需求。
若之前追问未获回应，先检查是否已经有答案，材料足够则结束追问，否则换一种明确问法。文件请点明所需文件的具体用途并索取路径。已有明确的意图和参数无需再次征求确认。"""

def last(rec):
    return rec['steps'][-1]['reply']

def inspect_plan(rec):
    try:
        check(last(rec), rec['refs'])
        return ''
    except Exception as e:
        return diagnostic(e)

def turns_used(rec):
    return sum(not x['internal'] for x in rec['steps'])

async def proceed(llm, rec, case, review=False, error=''):
    """First continue the same agent on validation feedback, optionally replan independently."""
    if rec.get('error') or not rec['steps']:
        return
    prompt = REVIEW if review else ENHANCED
    if review:
        evidence = [x['user'] for x in rec['steps'] if not x['internal']]
        signal = error or ('问题未得到回答' if last(rec)['ask'] else inspect_plan(rec))
        request = json.dumps(dict(用户原话=evidence,待核对提案=last(rec),
                                  诊断=signal or '结构检查通过，仍须核对用户目标'),ensure_ascii=False)
        audit = dict(steps=[], tokens=0)
        try:
            await decide(llm, audit, prompt, request, internal=True)
        finally:
            rec['tokens'] += audit['tokens']
            if audit.get('transport'):
                rec.setdefault('transport',[]).extend(audit['transport'])
        rec['steps'].extend(audit['steps'])
    elif last(rec)['ask']:
        return
    issues = set()
    for _ in range(9):
        obj = last(rec)
        if obj['ask']:
            if turns_used(rec) >= 7:
                break
            user = respond_to(case, rec, obj['ask'])
            if not user:
                break
            await decide(llm, rec, prompt, expose(user, rec['refs']))
        else:
            issue = inspect_plan(rec)
            if not issue or len(issues)>=2 or issue in issues:
                break
            issues.add(issue)
            await decide(llm, rec, prompt,
                         '系统校验未通过：'+issue+'。请核对历史信息，修正参数或询问缺项，返回完整决策。', True)

async def variant(llm,sem,case,name,arm):
    parent = {'C':'B','D0':'C','D':'D0'}[arm]
    target = RUN/arm/name
    source = RUN/parent/name
    async with sem:
        rec = load(source)
        failure = ''
        if arm=='D':
            run = load(RUN/'run_D0'/name)
            if not run['invoked'] or not run['issue']:
                # D0 is just D's first attempt. Reuse it on success, never double-submit.
                save(RUN/'run_D'/name,run)
                save(target,rec)
                return
            failure = '隔离试执行或结果核验失败，'+run['issue']
        before = len(rec['steps'])
        start = time.monotonic()
        try:
            await proceed(llm,rec,case,arm!='C',failure)
            if arm=='D' and last(rec)==load(source)['steps'][-1]['reply']:
                save(RUN/'run_D'/name,run)
        except Exception as exc:
            rec['error']=type(exc).__name__
        rec['complete']=not pending_after(case,rec)
        rec['elapsed']+=round(time.monotonic()-start,2)
        save(target,rec)
        print(arm,name,len(rec['steps'])-before,rec.get('error',''),flush=True)

async def run_loop():
    llm = client()
    sem = asyncio.Semaphore(int(os.getenv('REVIEW_WORKERS','10')))
    jobs = {}
    for arm in ('D','D0','C'):
        (RUN/arm).mkdir(exist_ok=True)
        for k,case in matrix().items():
            for v in range(1,7):
                name=f'{k}-{v}.json'
                if not (RUN/arm/name).exists():
                    jobs[arm,name]=case
    running=set()
    while jobs or running:
        for arm,name in list(jobs):
            if len(running)>=24:
                break
            dep = {'C':'B','D0':'C','D':'run_D0'}[arm]
            if (RUN/dep/name).exists():
                running.add(asyncio.create_task(variant(llm,sem,jobs.pop((arm,name)),name,arm)))
        if running:
            done,running=await asyncio.wait(running,timeout=1,return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        else:
            await asyncio.sleep(1)

if __name__=='__main__':
    asyncio.run(run_loop())
