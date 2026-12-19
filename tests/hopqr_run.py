"""Paired fresh runs. Keep model calls and isolated native Skill execution in separate processes."""
import asyncio
import os
import random
import subprocess
import sys

os.environ.setdefault('DIALOGUE_EVAL_RUN','agent_hopqr')
import hopqr_policy as pol
from agent_variant_retry import interrupted

av=pol.av
RUN=av.RUN


def label(a,extra):
    # The old agent_variants.py H invocation actually installs I's contract.
    return ('Href' if a=='H' else a)+('_extra' if extra else '')


async def batch(jobs,retry):
    av.driver.PROMPT_E=av.PROMPT_G
    av.driver.gate=av.semantic
    av.driver.require_auxiliary=False
    av.driver.decide_e=pol.decide
    llm=av.client()
    sem=asyncio.Semaphore(5 if retry else 48)
    async def run(a,k,c,v):
        pol.arm.set(a[0])
        await av.one(llm,sem,k,c,v,arm=a)
    random.Random(2912).shuffle(jobs)
    await asyncio.gather(*(run(*job) for job in jobs))


async def worker(jobs):
    pending={}
    for suffix in ['0','']:
        for a,k,c,v in jobs:
            pending.setdefault(a+suffix,set()).add(f'{k}-{v}.json')
    rt=av.SkillRuntime(av.SKILLS,traffic_cache_root=RUN/'cache')
    with av.patch.object(av.rn.httpx,'AsyncClient',lambda *a,**kw:av.REAL_ASYNC_CLIENT(
            *a,transport=av.httpx.MockTransport(av.respond),**kw)):
        while any(pending.values()):
            todo=[]
            for group,names in pending.items():
                if not names:
                    continue
                dest=RUN/('run_'+group)
                names.difference_update(os.listdir(dest))
                ready=names.intersection(os.listdir(RUN/group))
                todo.extend((RUN/group/f,dest/f) for f in sorted(ready)[:2])
            if todo:
                await asyncio.gather(*(av.execute(rt,*pair) for pair in todo[:8]))
            else:
                await asyncio.sleep(.5)


async def main():
    extra='extra' in sys.argv
    retry='retry' in sys.argv
    cases=av.matrix()
    if extra:
        from hopqr_extra import variants
        cases=variants(cases)
    jobs=[]
    for a in 'HOPQR':
        name=label(a,extra)
        for k,c in cases.items():
            for v in range(1,7):
                if not retry or interrupted(av.load(RUN/name/f'{k}-{v}.json')):
                    jobs.append((name+('_retry' if retry else ''),k,c,v))
    if 'worker' in sys.argv:
        return await worker(jobs)
    for a in {job[0] for job in jobs}:
        for d in (a,a+'0','run_'+a,'run_'+a+'0'):
            (RUN/d).mkdir(exist_ok=True)
        (RUN/f'prompt_{a}.txt').write_text(av.PROMPT_G if a.startswith('H') else pol.prompt,encoding='utf8')
    print('jobs',len(jobs),flush=True)
    p=subprocess.Popen([sys.executable,__file__,*sys.argv[1:],'worker'])
    try:
        task=asyncio.create_task(batch(jobs,retry))
        while not task.done() and p.poll() is None:
            await asyncio.sleep(1)
        if p.poll():
            raise RuntimeError('worker failed')
        await task
        if p.wait(900):
            raise RuntimeError('worker failed')
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait()


if __name__=='__main__':
    asyncio.run(main())
