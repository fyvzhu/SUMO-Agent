"""Real model + isolated MySQL + HTTP + native SUMO and two independent log sinks."""
from dialogue_view import response_text, confirmed_preview
import asyncio,json,os,shutil,subprocess,sys,time
from pathlib import Path
from uuid import uuid4
import httpx
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'tests'))
from run_places_isolated import allocate,ready,stop

async def exercise(root):
    owner='repair-api-'+uuid4().hex[:8];sid=None;report={'directory':str(root),'user_id':owner,'cases':[]}
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8103',timeout=150) as client:
        async def chat(text):
            nonlocal sid
            r=await client.post('/api/chat',json={'user_id':owner,'text':text,'message_id':uuid4().hex,**({'session_id':sid} if sid else {})});r.raise_for_status()
            data=r.json();sid=data['session_id'];return data
        async def get(path):
            r=await client.get(path,params={'user_id':owner,'session_id':sid});r.raise_for_status();return r
        async def confirm(summary):
            reply=await chat('确认');job=next(m['object']['id'] for m in reply['messages'] if m.get('object') and m['object']['type']=='job')
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                status=(await get('/api/jobs/'+job)).json()
                if status['status'] not in {'PENDING','RUNNING'}:return status
                await asyncio.sleep(.5)
            raise TimeoutError('API job did not finish')
        async def check(name,prompt,expected,success=True,change_to=None,reject_to=None):
            summary=await chat(prompt if reject_to else prompt+'，默认目录');initial=response_text(summary)
            case={'name':name,'prompt':prompt,'initial_summary':summary};report['cases'].append(case)
            assert confirmed_preview(summary) == (reject_to is None),initial
            assert '如需更改输出目录' not in initial,initial
            if reject_to is not None:
                failure=await chat('确认');case['directory_error']=failure
                assert not confirmed_preview(failure),failure
                assert not any(m.get('object') and m['object']['type']=='job' for m in failure['messages'])
                assert reject_to.read_text(encoding='utf-8')=='preserve'
            if change_to is not None:
                summary=await chat('输出目录为 '+str(change_to))
                assert '如需指定输出目录' not in response_text(summary)
                assert '如需更改输出目录' not in response_text(summary)
                assert summary['messages'][-1]['interaction']['directory'] == str(change_to),summary
            case['summary']=summary;text=initial+'\n'+response_text(summary)
            assert confirmed_preview(summary) and text.strip()
            case['job']=await confirm(summary);assert case['job']['status']==('SUCCESS' if success else 'FAILED'),case['job']
            params=case['job']['parameters']
            for key,value in expected.items():
                assert params.get(key)==value,(key,params)
            if success:
                case['resource']=(await get('/api/networks/'+case['job']['network_id'])).json()
                for kind in case['resource']['artifacts']:
                    response=await get('/api/networks/'+case['job']['network_id']+'/artifacts/'+kind)
                    assert kind=='log' or response.content,kind
                if case['resource']['parameters'].get('network_type')=='real':assert 'poly' in case['resource']['artifacts']
                if change_to is not None:
                    assert case['job']['parameters']['output_dir']==str(change_to)
                    assert not list(change_to.glob('manifest*.json'))
                    expected_suffix = '.rou.xml' if case['resource']['parameters']['network_type'] == 'traffic' else '.net.xml'
                    assert len(list(change_to.glob('*' + expected_suffix))) == 1
            case['passed']=True
            (root/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            return case
        chosen=root/'custom-grid';chosen.mkdir();(chosen/'keep.txt').write_text('preserve',encoding='utf-8')
        grid=await check('grid','生成一个3×3简化路网，道路长度300米，每个方向3车道。',
            dict(nx=3,ny=3,lanes=3,road_length_m=300),change_to=chosen)
        assert (chosen/'keep.txt').read_text()=='preserve'
        nid=grid['job']['network_id']
        import xml.etree.ElementTree as ET
        net=ET.fromstring((await get('/api/networks/'+nid+'/artifacts/network')).content)
        edge=next(e.get('id') for e in net.findall('edge') if not e.get('id','').startswith(':'))
        target=root/'custom-edit'
        await check('edit',f'将路网编号 {nid} 的 Edge ID {edge} 限速改为30公里每小时。',dict(operation='set_speed',speed_kmh=30),change_to=target)
        target=root/'custom-traffic'
        await check('traffic',f'为路网编号 {nid} 生成随机车流，车辆总数3辆，时段0到60秒。',dict(method='random',vehicle_count=3),change_to=target)
        real=await check('real-bbox','下载真实路网，bbox=[116.3896,39.8989,116.3933,39.9059]。',
            dict(bbox=[116.3896,39.8989,116.3933,39.9059]))
        assert '车辆 passenger' not in response_text(real['summary'])
        poly=(await get('/api/networks/'+real['job']['network_id']+'/artifacts/poly')).content
        assert len(ET.fromstring(poly).findall('poly'))>0
        reply=await chat('按地名范围下载北京天安门的真实路网，默认目录')
        assert response_text(reply) and not any((m.get('object') or {}).get('type')=='job' for m in reply['messages']);await chat('取消')
        await check('real-failure','下载真实路网，bbox=[116.3905678,39.9071482,116.3919619,39.9075289]。',dict(network_type='real'),success=False)
        for kind,prompt in [('grid','生成3×3简化路网，道路长度100米，每方向1车道'),
            ('edit',f'将路网编号 {nid} 的 Edge ID {edge} 限速改为25公里每小时'),
            ('traffic',f'为路网编号 {nid} 生成3辆边界随机车流，时段0到60秒')]:
            occupied=root/('occupied-'+kind+'.txt');occupied.write_text('preserve',encoding='utf-8')
            await check('recover-'+kind,prompt+'，输出目录指定为 '+str(occupied)+'。',
                {},change_to=root/('recovered-'+kind),reject_to=occupied)
    report['session_id']=sid
    report['passed']=True
    (root/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report

async def browser_check(root,report):
    from playwright.async_api import async_playwright,expect
    errors=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch(executable_path=r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',headless=True)
        try:
            page=await browser.new_page(viewport={'width':1440,'height':1080})
            page.on('pageerror',lambda error:errors.append(str(error)))
            await page.goto('http://127.0.0.1:5177')
            await expect(page.locator('#message-input')).to_be_enabled(timeout=20000)
            await page.locator('#user-id').fill(report['user_id']);await page.locator('#user-id').press('Enter')
            summary=page.locator('[data-interaction="confirm"] .agent-markdown').last
            await expect(summary).to_be_visible(timeout=190000)
            await summary.scroll_into_view_if_needed();await expect(summary).to_be_visible()
            await page.screenshot(path=str(root/'directory_confirmation.png'))
            assert not errors,errors
            report['browser']={'intro_visible':True,'change_guidance_visible':False,'errors':errors}
        finally:await browser.close()

def main():
    url,name=asyncio.run(allocate());root=ROOT/'tests/results'/('repair_api_'+uuid4().hex[:10]);root.mkdir(parents=True)
    environment=os.environ.copy();environment.update(DATABASE_URL=url,LOG_DIR=str(root/'log'),OUTPUT_ROOT=str(root/'outputs'),UPLOAD_ROOT=str(root/'uploads'),PYTHONUTF8='1')
    process=frontend=None;report=None
    with (root/'stdout.log').open('w',encoding='utf-8') as out,(root/'stderr.log').open('w',encoding='utf-8') as err:
        try:
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.api.app:app','--host','127.0.0.1','--port','8103'],cwd=ROOT,env=environment,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
            ready('http://127.0.0.1:8103/health',process)
            if '--browser' in sys.argv:
                frontend=subprocess.Popen([shutil.which('node'),str(ROOT/'frontend/node_modules/vite/bin/vite.js'),
                    '--config',str(ROOT/'tests/vite_directory_guidance.config.mjs')],cwd=ROOT,env=environment,
                    stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
                ready('http://127.0.0.1:5177',frontend)
            report=asyncio.run(exercise(root))
            if frontend:asyncio.run(browser_check(root,report))
        finally:stop(frontend);stop(process)
    stdout=(root/'stdout.log').read_text(encoding='utf-8');file=(root/'log/app.log').read_text(encoding='utf-8')
    for phrase in ['已返回有效地图数据','真实路网背景转换成功','[任务失败]','No edges loaded']:
        assert phrase in stdout and phrase in file,phrase
    assert 'Logging error' not in stdout+(root/'stderr.log').read_text(encoding='utf-8')
    report.update(database=name,stdout_and_file=True)
    (ROOT/'tests/results/latest').mkdir(parents=True, exist_ok=True)
    (ROOT/'tests/results/latest/network_repair_api.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':True,'directory':str(root),'cases':len(report['cases'])}))
if __name__=='__main__':main()
