"""Actual model/Vite/API/MySQL/Skill/SUMO plus real Edge Canvas and downloads."""
from dialogue_view import confirmed_preview
import asyncio,json,sys,time
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock,patch
import httpx
from playwright.async_api import async_playwright,expect

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
BASE='http://127.0.0.1:5176'
EDGE=r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'


async def seed(url,name):
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from backend.persistence.models.base import Base
    from backend.persistence.models.dialogue_state_record import DialogueStateRecord
    from backend.domain.state import DialogueState
    from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
    from backend.simulation.jobs import NetworkJobManager
    from backend.skill_runtime.runtime import SkillRuntime
    from backend.infrastructure.sumo import real_network as rn
    from test_network_visualization_background import scene_osm
    engine=create_async_engine(url)
    async with engine.begin() as connection:await connection.run_sync(Base.metadata.create_all)
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    manager=NetworkJobManager(sessions,ROOT/'outputs/diagnostics'/name,SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60))
    await manager.start();cases=[]
    try:
        for kind in ('simplified','real'):
            owner='visual-'+kind+'-'+uuid4().hex[:8];state=DialogueState(owner);sid=state.new_session().session_id
            async with sessions() as session:await DialogueStateRepository(session).save(state)
            parameters={'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':2} if kind=='simplified' else {
                'network_type':'real','area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]}
            with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
                job=await manager.submit_network(owner,parameters,uuid4().hex,session_id=sid)
                await manager._tasks[job['id']]
            assert (await manager.get_job(owner,job['id']))['status']=='SUCCESS'
            catalog=await manager.source_catalog(owner,job['network_id'])
            cases.append({'kind':kind,'owner':owner,'session_id':sid,'network_id':job['network_id'],
                'edge_id':next(iter(catalog.edges)),'source_sha256':catalog.source_sha256})
    finally:await manager.close();await engine.dispose()
    (ROOT/'tests/results/live/visualization_seed.json').write_text(json.dumps(cases,indent=2),encoding='utf-8')


async def main():
    cases=json.loads((ROOT/'tests/results/live/visualization_seed.json').read_text(encoding='utf-8'))
    report={'actual_model':True,'actual_vite':True,'actual_mysql':True,'actual_sumo':True,'osm_source':'controlled OSM fixture with building','cases':[]}
    target=ROOT/'tests/results/live/visualization_live_result.json'
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    async with httpx.AsyncClient(base_url=BASE,timeout=150) as client,async_playwright() as playwright:
        proposal=await client.post('/api/chat',json={'user_id':'background-params-'+uuid4().hex,'message_id':uuid4().hex,
            'text':'生成真实路网，bbox=[116.399,39.899,116.402,39.902]，默认目录'})
        proposal.raise_for_status()
        assert confirmed_preview(proposal.json()),proposal.text
        report['background_no_user_switch']=True;save()
        browser=await playwright.chromium.launch(executable_path=EDGE,headless=True)
        try:
            for item in cases:
                row={**item,'steps':[]};report['cases'].append(row)
                owner,sid=item['owner'],item['session_id'];identity={'user_id':owner,'session_id':sid}
                async def chat(text=None,obj=None):
                    r=await client.post('/api/chat',json={**identity,'message_id':uuid4().hex,**({'text':text} if text else {'attachments':[{'resource_id':obj['id'],'type':obj['type']}]})})
                    r.raise_for_status();value=r.json();row['steps'].append(value);save();return value
                await chat(obj={'type':'network','id':item['network_id']})
                preview=await chat(f"将 Edge ID {item['edge_id']} 的限速改为25公里/小时，默认目录")
                descriptor=next(m['visualization'] for m in preview['messages'] if m.get('visualization'))
                assert descriptor['stage']=='planned' and descriptor['edge_ids']==[item['edge_id']],descriptor
                keys={'operation','edge_ids','lane_ids','junction_ids','other_network_id','expected_source_sha256','task_id','plan_fingerprint'}
                body={k:v for k,v in descriptor.items() if k in keys}
                r=await client.post(f"/api/networks/{item['network_id']}/visualization",params=identity,json=body)
                r.raise_for_status();view=r.json();assert view['selected_edges']==[item['edge_id']]
                page=await browser.new_page(viewport={'width':1440,'height':950});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                async def enter():
                    await page.goto(BASE);await expect(page.locator('#message-input')).to_be_enabled(timeout=20000);await page.locator('#user-id').fill(owner);await page.locator('#user-id').press('Enter')
                    await expect(page.locator('[data-interaction="confirm"] .agent-markdown').last).to_be_visible(timeout=190000)
                await enter()
                await page.get_by_role('button',name='查看修改目标与计划',exact=True).last.click()
                await expect(page.locator('.network-viewer .viewer-notice')).to_have_count(0,timeout=20000)
                await page.get_by_role('button',name='属性与叠加对比',exact=True).click()
                canvas=page.locator('.viewer-map canvas');await expect(canvas).to_be_visible()
                await page.wait_for_function("document.querySelector('.viewer-map canvas').width>100")
                points=[p for edge in view['edges'] for p in edge['shape']]
                box=await canvas.bounding_box();w,h=box['width'],box['height']
                low=[min(p[i] for p in points) for i in (0,1)];high=[max(p[i] for p in points) for i in (0,1)]
                scale=min((w-60)/max(high[0]-low[0],20),(h-60)/max(high[1]-low[1],20))
                shape=next(e for e in view['edges'] if e['id']==item['edge_id'])['shape']
                p=[(shape[0][i]+shape[1][i])/2 for i in (0,1)]
                await canvas.click(position={'x':(p[0]-(low[0]+high[0])/2)*scale+w/2,'y':h/2-(p[1]-(low[1]+high[1])/2)*scale})
                await expect(page.locator('.viewer-inspector')).to_contain_text(item['edge_id'])
                await page.get_by_role('button',name='放大',exact=True).click();await page.get_by_role('button',name='全图',exact=True).click()
                await page.get_by_label('目标车道',exact=True).check();await page.get_by_label('连接',exact=True).check()
                async with page.expect_download() as download:await page.get_by_role('button',name='导出图片',exact=True).click()
                image=await download.value;await image.save_as(str(ROOT/f"tests/results/live/visualization_{item['kind']}.png"))
                assert (ROOT/f"tests/results/live/visualization_{item['kind']}.png").stat().st_size>1000
                await page.screenshot(path=str(ROOT/f"tests/results/live/visualization_{item['kind']}_preview.png"),full_page=True)
                await page.get_by_label('关闭路网预览',exact=True).click()
                updated=await chat('将新的限速改为27公里/小时')
                assert any(m.get('visualization') for m in updated['messages'])
                stale=await client.post(f"/api/networks/{item['network_id']}/visualization",params=identity,json=body)
                assert stale.status_code==409,stale.text
                confirmed=await chat('确认');obj=next(m['object'] for m in confirmed['messages'] if m.get('object'))
                start=time.monotonic()
                while True:
                    r=await client.get('/api/jobs/'+obj['id'],params=identity);r.raise_for_status();job=r.json()
                    if job['status'] not in {'PENDING','RUNNING'}:break
                    assert time.monotonic()-start<120;await asyncio.sleep(.5)
                assert job['status']=='SUCCESS',job.get('error')
                if item['kind']=='real':
                    # Road SUCCESS precedes automatic background preparation.
                    # Wait for the downloadable layer before testing its viewer control.
                    background_start=time.monotonic()
                    while True:
                        available=await client.get('/api/networks',params=identity);available.raise_for_status()
                        record=next(n for n in available.json()['networks'] if n['id']==job['network_id'])
                        assert 'background' not in record['metadata']
                        if 'poly' in record['artifacts']:break
                        assert time.monotonic()-background_start<120,'Automatic background did not publish'
                        await asyncio.sleep(.25)
                source=await client.post(f"/api/networks/{item['network_id']}/visualization",params=identity,json={})
                assert source.json()['source_sha256']==item['source_sha256']
                await page.reload();await page.locator('#user-id').fill(owner);await page.locator('#user-id').press('Enter')
                button=page.get_by_role('button',name='查看实际修改前后对比',exact=True)
                await expect(button).to_be_visible(timeout=20000);await button.click()
                await expect(page.locator('.network-viewer .viewer-notice')).to_have_count(0,timeout=20000)
                await page.get_by_role('button',name='属性与叠加对比',exact=True).click()
                await expect(page.locator('.viewer-inspector')).to_contain_text('变化')
                await page.get_by_label('对比显示模式',exact=True).select_option('before')
                await page.get_by_label('对比显示模式',exact=True).select_option('after')
                await page.get_by_label('对比显示模式',exact=True).select_option('overlay')
                await page.screenshot(path=str(ROOT/f"tests/results/live/visualization_{item['kind']}_diff.png"),full_page=True)
                if item['kind']=='real':
                    await expect(page.get_by_label('背景',exact=True)).to_be_enabled()
                    await page.get_by_label('背景',exact=True).uncheck();await page.get_by_label('背景',exact=True).check()
                assert not errors,errors
                row.update(passed=True,stale_plan_rejected=True,canvas_and_export=True,actual_diff=True,job_status=job['status'],browser_errors=errors)
                save();await page.close()
        finally:await browser.close()
    report['passed']=True;save();print(json.dumps({'passed':True,'cases':len(report['cases'])}),flush=True)


if __name__=='__main__':
    try:asyncio.run(main())
    except BaseException:
        import traceback
        (ROOT/'tests/results/live/visualization_live_error.txt').write_text(traceback.format_exc(),encoding='utf-8')
        raise
