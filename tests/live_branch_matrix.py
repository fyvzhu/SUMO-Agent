"""Live opt-in. Run through run_isolated_mysql_suite.py live_branch_matrix only."""
import asyncio, contextvars, json, os, re, socket, time, traceback, hashlib, shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
import uvicorn
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright, expect
from test_demand_binding_api import WorkspaceApiCase
from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
from backend.agent.context_builder import operation
from backend.agent.runtime import Agent
from backend.agent.turn import Turn
from helpers import ROOT
if os.environ.get('NETWORK_QUESTIONS'):
    from network_questions import branches, converse
elif os.environ.get('CAMPUS'):
    from campus_inputs import branches
else:
    from matrix_inputs import branches

out = ROOT / 'tests/results/branch-matrix' / os.environ.get('BATCH','pilot')
current = contextvars.ContextVar('capture',default=None)
records = {}

def snap(t):
    if not t: return {}
    return dict(id=t.task_id, skill=t.skill, op=operation(t), status=t.status,
                slots=dict(t.slots), slot=(t.interaction or {}).get('slot'),output=t.output_mode)

def dump(key,rec):
    target = out/(key+'.json')
    pending = target.with_suffix('.tmp')
    pending.write_text(json.dumps(rec,ensure_ascii=False,default=str,indent=1),encoding='utf-8')
    pending.replace(target)

def watch(model):
    run, act, generate = Agent.run, Turn.act, type(model)._agenerate_with_cache

    async def observe(self, engine, state, *args, **kw):
        token=current.set(records.get(state.user_id))
        try: return await run(self,engine,state,*args,**kw)
        finally: current.reset(token)

    async def calls(self,*args,**kw):
        start=time.monotonic()
        result=await generate(self,*args,**kw)
        rec=current.get()
        if rec:
            for gen in result.generations:
                m=gen.message
                rec['calls'].append(dict(turn=len(rec['turns']),time=round(time.monotonic()-start,2),
                    id=m.id,text=re.sub(r'(?is)<think(?:ing)?>.*?(?:</think(?:ing)?>|$)','',m.text),
                    tools=m.tool_calls,usage=m.usage_metadata,model=m.response_metadata.get('model_name')))
        return result

    async def actions(self,name,arg):
        rec=current.get()
        if not rec: return await act(self,name,arg)
        row=dict(turn=len(rec['turns']),name=name,before=snap(self.state.active_task))
        rec['actions'].append(row)
        try:
            r=await act(self,name,arg)
            row['after']=snap(self.state.active_task)
            if name in ('run_query','validate_task','cancel_task','resume_task','suspend_task','submit_task'):
                row['result']=r
            if name=='submit_task' and self.committed: row['job']=self.object.id
            return r
        except Exception as e:
            row['error']=str(e)[:300]
            raise

    from contextlib import ExitStack
    stack=ExitStack()
    for typ,key,fn in [(Agent,'run',observe),(Turn,'act',actions),(type(model),'_agenerate_with_cache',calls)]:
        stack.enter_context(patch.object(typ,key,fn))
    return stack

class Matrix(WorkspaceApiCase):
    async def test_matrix(self):
        asyncio.get_running_loop().set_debug(False)
        out.mkdir(parents=True,exist_ok=True)
        if any(out.glob('*.json')): raise FileExistsError('Use a fresh BATCH to preserve earlier evidence')
        items, secondary=await branches(self,out)
        self.osm=asyncio.Semaphore(2)
        self.dialogue.agent.llm=None
        from backend.api.router.netedit import router as netedit_router, close_all
        self.app.include_router(netedit_router)
        self.addAsyncCleanup(close_all)
        self.app.mount('/',StaticFiles(directory=ROOT/'frontend/dist',html=True))
        server=uvicorn.Server(uvicorn.Config(self.app,log_config=None,access_log=False))
        limit=asyncio.Semaphore(int(os.getenv('WORKERS','10')))
        with socket.socket() as sock, watch(self.dialogue.agent.model()):
            sock.bind(('127.0.0.1',0))
            self.url='http://127.0.0.1:'+str(sock.getsockname()[1])
            worker=asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if worker.done(): await worker;raise RuntimeError('server')
                    await asyncio.sleep(.1)
                async with async_playwright() as pw:
                    self.browser=await pw.chromium.launch(channel='msedge',headless=True,args=[
                        '--disable-background-timer-throttling','--disable-renderer-backgrounding'])
                    async def case(i,key,args,mode):
                        async with limit:
                            await self.check('matrix'+str(i),key,mode,args,secondary)
                    jobs=[(k+'-'+mode,args,mode) for mode in ('full','multi','cancel','resume')
                          for k,args in items.items() if re.fullmatch(os.environ['CASES'],k+'-'+mode)]
                    assert jobs
                    await asyncio.gather(*(case(i,*x) for i,x in enumerate(jobs)))
                    await self.browser.close()
            finally:
                server.should_exit=True
                await worker

    async def check(self,owner,key,mode,args,secondary):
        start,detail,files=args
        group,op,_=key.split('-')
        rec=records[owner]=dict(key=key,user=owner,turns=[],calls=[],actions=[],errors=[])
        page=await self.browser.new_page(viewport={'width':1550,'height':1100})
        page.on('pageerror',lambda err:rec['errors'].append(str(err)[:350]))
        page.set_default_timeout(65000)
        field=page.locator('#message-input')
        messages=page.locator('.agent-markdown, .bot-bubble [role=alert]')
        async def shot(t,label):
            path=key+'-'+str(len(rec['turns']))+label+'.jpg'
            await page.screenshot(path=str(out/path),type='jpeg',quality=79,timeout=20000)
            t[label]=path

        async def turn(text,attachments=()):
            t=dict(input=text,files=[Path(p).name for p in attachments])
            rec['turns'].append(t)
            dump(key,rec)
            await expect(field).to_be_enabled(timeout=60000)
            if attachments:
                await page.locator('input[type=file]').set_input_files([str(p) for p in attachments])
                await expect(page.locator('.pending-files .file-chip')).to_have_count(len(attachments),timeout=65000)
            await field.fill(text)
            n=await messages.count()
            async with page.expect_response(lambda r:r.url.endswith('/api/chat'),timeout=50000) as pending:
                await page.get_by_role('button',name='发送',exact=True).click()
            response=await pending.value
            t['http']=response.status
            assert response.ok
            if not n: await shot(t,'pending')
            await messages.nth(n).wait_for(state='visible',timeout=235000)
            await expect(field).to_be_enabled(timeout=30000)
            async def read_result(label):
                res=await self.client.get('/api/chat/history',params={'user_id':owner,'session_id':sid})
                msg=res.json()['messages'][-1]
                t[label+'Body']=msg.get('text')
                t[label+'UI']=await messages.last.inner_text()
                t[label+'Trace']=msg.get('progress')
                t[label+'Media']=[k for k in ('chart','visualization','object') if msg.get(k)]
                await shot(t,label)
            await read_result('reply')
            if op=='visualize' and 'visualization' in t['replyMedia']:
                await page.locator('.preview-button').last.click()
                try:
                    await page.wait_for_function("()=>document.querySelector('.native-pair img')?.naturalWidth>0",timeout=50000)
                    t['nativeReady']=True
                except Exception:
                    t['nativeReady']=False
                await shot(t,'native')
                await page.get_by_text('属性与叠加对比',exact=True).click()
                await page.locator('.viewer-map canvas').wait_for(state='visible')
                await page.wait_for_timeout(750)
                await shot(t,'overlay')
                await page.locator('.network-viewer-close').click()
            async with self.sessions() as session:
                state=await DialogueStateRepository(session).load(owner)
            t.update(task=snap(state.active_task),paused=[snap(x) for x in state.paused_tasks])
            dump(key,rec)
            jobid=next((a['job'] for a in rec['actions'] if 'job' in a and a['turn']==len(rec['turns'])),None)
            if jobid:
                for i in range(1020 if os.getenv('NETWORK_QUESTIONS') else 435):
                    job=await self.manager.get_job(owner,jobid,session_id=sid)
                    if job['status'] not in ('PENDING','RUNNING'): break
                    await asyncio.sleep(1)
                t['job']=job
                dump(key,rec)
                if job['status']=='SUCCESS':
                    kind='routes' if group.startswith('t') else 'network'
                    p=await self.manager.artifact(owner,job['network_id'],kind,session_id=sid)
                    if p:
                        copy=out/(key+('.rou.xml' if kind=='routes' else '.net.xml'))
                        shutil.copyfile(p,copy)
                        root=ET.parse(copy).getroot()
                        t['artifact']=dict(file=copy.name,sha=hashlib.sha256(copy.read_bytes()).hexdigest(),
                            vehicles=len(root.findall('vehicle')),edges=len([e for e in root.findall('edge') if not e.get('function')]))
                await messages.nth(n+1).wait_for(state='visible',timeout=115000)
                await read_result('result')
            dump(key,rec)
            return t['task']

        try:
            await page.goto(self.url)
            await expect(page.locator('.add-file')).to_be_enabled(timeout=30000)
            user=page.locator('#user-id')
            await expect(user).to_be_enabled(timeout=60000)
            await user.fill(owner)
            await expect(user).to_have_value(owner)
            await user.press('Enter')
            sid=rec['sid']=await (await page.wait_for_function("id=>localStorage.getItem('sumo-session:'+id)",arg=owner,timeout=90000)).json_value()
            if os.environ.get('NETWORK_QUESTIONS'):
                await converse(int(group[1:]), turn, rec, secondary, self.osm)
                return
            if mode=='full':
                task=await turn(start+'。'+detail,files)
            else:
                task=await turn(start)
                if os.getenv('PICK') and mode in ('resume','cancel','multi') and task.get('op')!=op:
                    from backend.domain.interaction import numbered_choices
                    async with self.sessions() as s:
                        active=(await DialogueStateRepository(s).load(owner)).active_task
                    items=numbered_choices(active.interaction) if active else {}
                    idx=next((i for i,v in items.items() if op in v.get('updates',{}).values()),None)
                    if idx:
                        task=await turn(str(idx))
                    elif mode in ('resume','cancel'):
                        task=await turn('我选的具体操作是：'+start+'，我稍后补数据。')
                if mode=='cancel':
                    await turn('请取消当前任务。')
                    return
                if mode=='resume':
                    q,fs=secondary[group=='nq']
                    await turn('先挂起刚才的任务，另做一个独立查询。'+q+'，查完先别恢复。',fs)
                    if not any(a.get('result',{}).get('tool') for a in rec['actions'] if isinstance(a.get('result'),dict)):
                        await turn(q+'，用我上一条发的文件。')
                task=await turn(('恢复刚才挂起的任务。' if mode=='resume' else '')+detail,files)
            if os.getenv('FOLLOW'):
                for _ in range(3):
                    if not task or task.get('status')=='waiting_approval':break
                    rec['repair']=True
                    last=rec['turns'][-1].get('replyUI','')
                    if task.get('slot')=='output_mode':
                        more='默认目录'
                    elif task.get('op') in (None,op):
                        more={'set_oneway':'保留 1330333100#1 方向，删除反向道路 -1330333100#1。',
                              'set_permissions':'只改车道 ID 1322773462#0_0，禁止 truck，其他车道不动。',
                              'reroute':'保持车辆总数不变，尝试绕行，绕开 1459193570#5 的比例为50%。',
                              'edge_usage':'请现在查询经过 1459193570#5 的车辆数量。',
                              'connections':'只查路口 ID 12684994583 的连接，请直接查询。'}.get(op,detail)
                        if any(w in last[-68:] for w in ['确认','是否继续','授权']) and not task.get('slot'):
                            more='确认'
                    else:break
                    task=await turn(more)
            elif group not in ('tq','nq') and task.get('op')==op and task['status']!='waiting_approval':
                rec['repair']=True
                if task.get('slot')=='output_mode':
                    task=await turn('默认目录')
                else:
                    task=await turn('具体要求是：'+detail+(' 用我刚发的附件。' if files else ''))
            if group not in ('tq','nq') and task.get('op')==op and task['status']=='waiting_approval':
                if group=='ng' and op!='simplified':
                    async with self.osm: await turn('确认')
                else: await turn('确认')
        except Exception as exc:
            rec['exception']=traceback.format_exc()[-900:]
            try: await shot(rec,'error')
            except Exception: pass
        finally:
            rec['ended']=True
            dump(key,rec)
            print('DONE',key,len(rec['calls']),rec.get('exception','')[-125:],flush=True)
            await page.close()
