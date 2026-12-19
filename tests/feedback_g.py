"""Paired ablation on F. Never look at score, user simulator state or expected output to trigger recovery."""
from feedback_f import *

PROMPT_G = ENHANCED + '\n' + PROMPT_F.split('齐全为[]）。',1)[1]


def semantic(obj, refs, users):
    return screen(obj,refs,users,strict=False)


async def resume(llm,rec,case,name):
    s = rec['steps'][-1]
    users = [t['user'] for t in rec['steps'] if not t['internal']]
    obj, issue = decode(s['raw'],rec['refs'],users,semantic,require_aux=False)
    rec['recheck'] = s['issue']
    s.update(issue=issue, reply=obj)
    rec.pop('error',None)
    if issue:
        if issue == rec['recheck']:
            rec['error']='gate_blocked'
        else:
            await interact(llm,rec,case,issue,True)
    elif obj['ask'] and turns_used(rec)<7:
        assert not s.get('asked')
        s['asked']=True
        user=respond_to(case,rec,obj['ask'])
        if user:
            await interact(llm,rec,case,expose(user,rec['refs']))


async def run():
    driver.PROMPT_E=PROMPT_G
    driver.require_auxiliary=False
    driver.gate=semantic
    (RUN/'prompt_G.txt').write_text(PROMPT_G,encoding='utf8')
    llm=client()
    sem=asyncio.Semaphore(12)
    cases=matrix()
    pending={(k,v) for k in cases for v in range(1,7)}
    jobs=[]
    while pending:
        for k,v in list(pending):
            name=f'{k}-{v}.json'
            if not all((RUN/d/name).exists() for d in ('F','run_F')):
                continue
            pending.remove((k,v))
            if (RUN/'G'/name).exists():
                continue
            rec=load(RUN/'F0'/name)
            issue=rec['steps'][-1]['issue'] if rec['steps'] else ''
            if issue.startswith(('结构错误 ValueError needs ', '结构错误 ValueError goal_evidence ',
                                 '请在goal_evidence','仅有类别')):
                jobs.append(asyncio.create_task(one(llm,sem,k,cases[k],v,'G',resume)))
            else:
                for d in ('run_F0','run_F','F0','F'):
                    save(RUN/d.replace('F','G')/name,load(RUN/d/name))
        if pending:
            await asyncio.sleep(2)
    await asyncio.gather(*jobs)


if __name__=='__main__':
    arm='H' if '--fresh' in sys.argv else 'G'
    for d in (arm,arm+'0','run_'+arm,'run_'+arm+'0'):
        (RUN/d).mkdir(exist_ok=True)
    if 'worker' in sys.argv:
        asyncio.run(worker_f(arm))
    elif arm=='H':
        asyncio.run(run_f(arm,PROMPT_G,semantic,False))
    else:
        asyncio.run(run())
