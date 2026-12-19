"""Replay only unrecovered transport failures in separate folders, never replace originals."""
import sys
import agent_variants as av
import asyncio


def interrupted(rec):
    return rec.get('error') == 'OpenAIRateLimitError' or any(
        step.get('review', {}).get('error') == 'OpenAIRateLimitError' for step in rec['steps'])


async def replay(arm,selected,worker):
    name=arm+'_retry'
    if worker:
        rt=av.SkillRuntime(av.SKILLS,traffic_cache_root=av.RUN/'cache')
        with av.patch.object(av.rn.httpx,'AsyncClient',lambda *a,**kw:av.REAL_ASYNC_CLIENT(
                *a,transport=av.httpx.MockTransport(av.respond),**kw)):
            for group in (name+'0', name):
                for k,v in selected:
                    src=av.RUN/group/f'{k}-{v}.json'
                    dst=av.RUN/('run_'+group)/src.name
                    while not src.exists():
                        await asyncio.sleep(.3)
                    if not dst.exists():
                        await av.execute(rt,src,dst)
        return
    av.install(arm)
    av.driver.PROMPT_E=av.prompt(arm)
    av.driver.gate=av.semantic
    av.driver.require_auxiliary=False
    cases=av.matrix()
    llm=av.client()
    sem=asyncio.Semaphore(3)
    await asyncio.gather(*(av.feedback_f.one(llm,sem,k,cases[k],v,arm=name) for k,v in selected))


if __name__=='__main__':
    a=sys.argv[1]
    assert a in 'IJKLMN' and len(a)==1
    records=[av.load(f) for f in sorted((av.RUN/a).glob('*.json'))]
    assert len(records)==len(av.matrix())*6
    chosen=[(r['key'],r['v']) for r in records if interrupted(r)]
    print('interrupted',a,chosen,flush=True)
    if not chosen:
        sys.exit()
    for d in ('','run_'):
        for suffix in ('','0'):
            (av.RUN/(d+a+'_retry'+suffix)).mkdir(exist_ok=True)
    if 'worker' in sys.argv:
        asyncio.run(replay(a,chosen,True))
    else:
        p=av.subprocess.Popen([sys.executable,__file__,a,'worker'])
        try:
            asyncio.run(asyncio.wait_for(replay(a,chosen,False),600))
            assert p.wait(300)==0
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait()
