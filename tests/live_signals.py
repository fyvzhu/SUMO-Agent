"""Opt-in real browser + model tests using run_isolated_mysql_suite.py live_signals.

Set BATCH to a fresh directory name and CASES to a full-match regular expression.
campus-full downloads OSM and uploads the hand-written OD. For campus_saved-*
set CAMPUS_RESULT to the earlier campus-full output directory. SIGNAL_GUI=1
also opens a native SUMO window. SIGNAL_LIVE=1 enables all four strategies,
merges Shenzhen demand into a time-sorted file and probes the live catalog.
Set SIGNAL_END=3600 for full maps or RULES_ONLY=1 for a three-rule run. Use one worker when testing native windows.
"""
import asyncio, json, os, shutil, time, traceback
from pathlib import Path
from unittest.mock import patch
import live_branch_matrix as live
from live_branch_matrix import ROOT, out, records, snap, dump, expect, DialogueStateRepository

async def cases(*args):
    scenarios = {k:None for k in ('campus','grid_network_4_4','grid_network_5_5','shenzhen_network_29')}
    if os.getenv('SIGNAL_LIVE'):
        from xml.etree import ElementTree as ET
        for name in ('shenzhen_network_29','shenzhen_network_55'):
            folder=ROOT/'md文档/maps'/name
            filenames=ET.parse(folder/(name+'.sumocfg')).find('.//route-files').get('value').split(',')
            items=[e for f in filenames for e in ET.parse(folder/f).getroot()]
            # SUMO loads one route file incrementally. Disordered departures get skipped.
            routes=ET.Element('routes')
            routes.extend(sorted(items,key=lambda e:float(e.get('depart',e.get('begin',-1)))))
            ET.indent(routes)
            scenarios[name]=out/(name+'.rou.xml')
            ET.ElementTree(routes).write(scenarios[name],encoding='utf-8',xml_declaration=True)
    if os.getenv('CAMPUS_RESULT'):
        scenarios['campus_saved'] = Path(os.environ['CAMPUS_RESULT'])
    return scenarios, None

class Signals(live.Matrix):
    async def test_matrix(self):
        self.manager.skill_runtime.timeout_seconds=900
        if os.getenv('SIGNAL_LIVE'):
            from backend.infrastructure.sumo.signals import remote
            from backend.config.config import settings
            if settings.mylight_ssh_enabled:
                # Keep the user's backend listening on its own port during the isolated run.
                import socket
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',0))
                    url=f'http://127.0.0.1:{sock.getsockname()[1]}'
                self.enterContext(patch.object(settings,'mylight_base_url',url))
                await self.enterAsyncContext(remote.connection_lifespan())
            print('Live algorithms',list(await remote.catalog(probe=True)),flush=True)
        with patch.object(live,'branches',cases):
            await super().test_matrix()
            failed = [r['key'] for r in records.values() if not r.get('ok')]
            self.assertFalse(failed,failed)

    async def check(self,owner,key,mode,args,secondary):
        name=key.rsplit('-',1)[0]
        started=time.monotonic()
        strategies=['fixed_time','max_pressure','greedy']
        if os.getenv('SIGNAL_LIVE') and not os.getenv('RULES_ONLY'):
            strategies.append('unicorn')
        end=1800 if name.startswith('campus') else int(os.getenv('SIGNAL_END','420'))
        rec=records[owner]=dict(key=key,user=owner,turns=[],calls=[],actions=[],errors=[])
        page=await self.browser.new_page(viewport={'width':1550,'height':1100})
        page.on('pageerror',lambda err:rec['errors'].append(str(err)[:350]))
        field=page.locator('#message-input')
        messages=page.locator('.agent-markdown, .bot-bubble [role=alert]')
        async def turn(text,attachments=()):
            t=dict(at=round(time.monotonic()-started,2),input=text,files=[Path(p).name for p in attachments])
            rec['turns'].append(t)
            dump(key,rec)
            await expect(field).to_be_enabled(timeout=120000)
            if attachments:
                await page.locator('input[type=file]').set_input_files([str(p) for p in attachments])
                await expect(page.locator('.pending-files .file-chip')).to_have_count(len(attachments),timeout=65000)
            await field.fill(text)
            n=await messages.count()
            async with page.expect_response(lambda r:r.url.endswith('/api/chat'),timeout=100000) as pending:
                await page.get_by_role('button',name='发送',exact=True).click()
            response=await pending.value
            t['http']=response.status
            assert response.ok
            await messages.nth(n).wait_for(state='visible',timeout=260000)
            await expect(field).to_be_enabled(timeout=60000)
            t['reply']=await messages.nth(n).inner_text()
            print(key,t['reply'][:480],flush=True)
            dump(key,rec)
            jobid=next((a['job'] for a in rec['actions'] if 'job' in a and a['turn']==len(rec['turns'])),None)
            if jobid:
                for _ in range(7500):
                    job=await self.manager.get_job(owner,jobid,session_id=sid)
                    if job['status'] not in ('PENDING','RUNNING'): break
                    if await page.locator('.evaluation-progress').count():
                        t['progress']=await page.locator('.evaluation-progress').last.inner_text()
                    await asyncio.sleep(1)
                t['job']=job
                t['job_end']=round(time.monotonic()-started,2)
                print(key,job['status'],flush=True)
                dump(key,rec)
                if job['status']=='SUCCESS':
                    p=await self.manager.artifact(owner,job['network_id'],'metadata',session_id=sid)
                    row=await self.manager.get_network(owner,job['network_id'],session_id=sid)
                    if row['type']=='network':
                        shutil.copyfile(await self.manager.artifact(owner,row['id'],'network',session_id=sid),out/(key+'.net.xml'))
                    elif row['type']=='experiment':
                        p=await self.manager.artifact(owner,row['id'],'report_pdf',session_id=sid)
                        shutil.copytree(p.parent,out/key)
                await messages.nth(n+1).wait_for(state='visible',timeout=240000)
                t['result']=await messages.nth(n+1).inner_text()
                t['result_at']=round(time.monotonic()-started,2)
                print(key,t['result'][:450],flush=True)
            async with self.sessions() as session:
                state=await DialogueStateRepository(session).load(owner)
            t.update(task=snap(state.active_task),paused=[snap(x) for x in state.paused_tasks])
            dump(key,rec)
            await page.screenshot(path=str(out/(key+str(len(rec['turns']))+'.jpg')),quality=75)
            return t

        async def confirm():
            if t['task'].get('status')!='waiting_approval':
                raise AssertionError(t['task'])
            return await turn('确认执行')
        try:
            await page.goto(self.url)
            user=page.locator('#user-id')
            await expect(user).to_be_enabled(timeout=60000)
            await user.fill(owner)
            await user.press('Enter')
            sid=rec['sid']=await (await page.wait_for_function("id=>localStorage.getItem('sumo-session:'+id)",arg=owner,timeout=90000)).json_value()
            if name=='campus':
                t=await turn('请下载广州大学城（小谷围岛）的真实路网，按 WGS84 边界框西南角113.354,23.027，东北角113.422,23.073，使用默认目录。')
                t=await confirm()
                assert (out/(key+'.net.xml')).exists()
                csv=ROOT/'tests/fixtures/campus_signal_od.csv'
                assert csv.is_file(), csv
                t=await turn('请使用刚下载的路网和我上传的地理OD需求生成车流，坐标为WGS84，时间0到1800秒，默认目录。',[csv])
                if t['task'].get('status')=='waiting_user':
                    t=await turn('选择第1份路网，就是刚下载的广州大学城路网，其他参数保持不变，默认目录。')
                t=await confirm()
                assert t['job']['status']=='SUCCESS'
                files=[]
            elif name == 'campus_saved':
                files = [args/'network.net.xml', args/'traffic.rou.xml']
            else:
                d=ROOT/'md文档/maps'/name
                files=[next(d.glob('*.net.xml')),args or d/(name+'.rou.xml')]
                if (d/'osm_stops.add.xml').exists():files.append(d/'osm_stops.add.xml')
            goal='分析不同信号控制策略对交通拥堵的影响'
            names='Fixed-Time、Max-Pressure、Greedy'+('、Unicorn' if 'unicorn' in strategies else '')
            detail=f'比较 {names}，基准 Fixed-Time，主指标 ATT，使用默认目录，从0秒到{end}秒。'
            if mode=='full':
                t=await turn(('使用刚生成的车流与配套路网，' if not files else '使用附件，')+goal+'。'+detail,files)
            else:
                t=await turn(goal,files)
                if mode=='cancel':
                    t=await turn('取消当前分析任务')
                    assert not t['task'] and not t['paused'] and not any('job' in a for a in rec['actions'])
                    rec['ok']=True
                    return
                if mode=='resume':
                    original=t['task']['id']
                    t=await turn('暂时挂起分析，先帮我查询这份路网有多少条道路，查完后恢复刚才的分析。')
                    if t['task'] and t['task']['id']!=original and t['task'].get('status')=='waiting_user':
                        t=await turn('选择第1个路网，查询后恢复分析')
                    if not t['task']:
                        t=await turn('恢复原来的信号控制策略分析任务')
                    assert t['task']['id']==original
                t=await turn('选择Fixed-Time与Max-Pressure，从0秒到180秒，默认输出目录。')
                assert set(t['task']['slots']['strategies'])=={'fixed_time','max_pressure'}
            if name=='campus' and t['task'].get('status')=='waiting_user':
                t=await turn('选择刚生成的第1份车流，使用其配套路网。'+detail)
            if mode=='full':
                slots=t['task']['slots']
                assert slots.get('end')==end and slots.get('begin',0)==0,slots
                assert set(slots.get('strategies',[]))==set(strategies),slots
                assert slots.get('baseline')=='fixed_time',slots
            t=await confirm()
            assert t['job']['status']=='SUCCESS'
            assert '远程调用耗时' in await page.locator('.signal-result').last.inner_text(timeout=12000)
            await expect(page.locator('.signal-result img')).to_be_visible(timeout=12000)
            await page.get_by_role('tab',name='信号控制').click()
            await expect(page.locator('.sidebar-card .input-file')).to_have_count(
                3 if name.startswith('shenzhen') else 2, timeout=15000)
            await page.get_by_text('定位分析结果',exact=True).last.click()
            assert '模型回复暂不可用' not in t['result']
            experiment=json.loads((out/key/'experiment.json').read_text(encoding='utf8'))
            assert experiment['seeds']==[42] and experiment['replay_seed']==42
            assert len(experiment['runs'])==len(experiment['strategies'])
            assert experiment['ranking'] in await page.locator('.signal-result').last.inner_text()
            analysis=experiment['analysis']
            assert analysis['status']=='ready',analysis
            assert analysis['chat'] in t['result']
            assert 80 <= len(analysis['chat']) <= 220
            md_link=await page.locator('.signal-result a[download]').get_attribute('href')
            md=await page.request.get(self.url+md_link)
            body=await md.text()
            assert md.ok and analysis['summary'] in body and '| 策略 |' in body
            for k,points in analysis.items():
                if isinstance(points,list):
                    assert all(point in body for point in points)
                    if len(points)>1:
                        assert all('- '+point in body for point in points)
            await expect(page.locator('.signal-result tbody tr')).to_have_count(len(strategies) if mode=='full' else 2)
            await page.get_by_role('button',name='SUMO 仿真',exact=True).click()
            assert await page.locator('.signal-result dialog[open] select').count()==2
            await page.wait_for_function("()=>document.querySelector('.signal-result img')?.naturalWidth>0")
            link = await page.locator('.signal-result a').last.get_attribute('href')
            pdf = await page.request.get(self.url+link)
            assert pdf.ok and (await pdf.body()).startswith(b'%PDF')
            if os.getenv('SIGNAL_GUI'):
                await self.play(page,rec)
            else:
                await page.get_by_role('button',name='取消',exact=True).last.click()
            assert all('模型回复暂不可用' not in str(x.get('reply',''))+str(x.get('result','')) for x in rec['turns'])
            if mode == 'resume':
                actions = [a['name'] for a in rec['actions'] if 'error' not in a]
                assert 'resume_task' in actions and 'run_query' in actions
            rec['ok']=not rec['errors']
        except Exception:
            rec['failure']=traceback.format_exc()[-800:]
            print(key,rec['failure'],flush=True)
        finally:
            rec['seconds']=round(time.monotonic()-started,2)
            dump(key,rec)
            await page.close()

    async def play(self,page,rec):
        import ctypes
        from ctypes import wintypes
        from backend.api.router import experiments
        from backend.infrastructure.sumo.signals.experiment import launch
        windows=ctypes.windll.user32
        opened=[]
        def start(*args):
            process=launch(*args)
            opened.append(process)
            return process
        @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
        def inspect_window(hwnd, pid):
            owner=wintypes.DWORD()
            windows.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
            if owner.value==pid and windows.IsWindowVisible(hwnd):
                title=ctypes.create_unicode_buffer(512)
                windows.GetWindowTextW(hwnd,title,512)
                if 'SUMO' in title.value.upper():
                    rec['window']=title.value
                    windows.PostMessageW(hwnd,16,0,0)
            return True
        selectors=page.locator('.signal-result dialog select')
        await selectors.first.select_option('max_pressure')
        await selectors.last.select_option('real_world')
        with patch.object(experiments,'launch',start):
            async with page.expect_response(lambda r:'/api/experiments/' in r.url) as response:
                await page.get_by_role('button',name='开始仿真',exact=True).click()
            assert (await response.value).ok
        proc,=opened
        try:
            await asyncio.sleep(5)
            windows.EnumWindows(inspect_window,proc.pid)
            for _ in range(50):
                if proc.poll() is not None:break
                await asyncio.sleep(.2)
            rec['exit']=proc.poll()
            assert rec.get('window') and rec['exit']==0
        finally:
            if proc.poll() is None:
                proc.terminate()
