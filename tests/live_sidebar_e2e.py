"""Reuse native grid seeds: three real-model resume scenarios and actual Edge UI/TTL/delete."""
from dialogue_view import browser_reply, response_text, confirmed_preview, event_seen
import asyncio,json,os,sys,time
from pathlib import Path
from uuid import uuid4
import httpx
from playwright.async_api import async_playwright,expect

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
BASE='http://127.0.0.1:5176'
EDGE=r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'


async def expire(owner,sid):
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from backend.persistence.models.dialogue_state_record import DialogueStateRecord
    from backend.simulation.resources import owner_key
    engine=create_async_engine(os.environ['DATABASE_URL'])
    try:
        async with async_sessionmaker(engine)() as session:
            row=await session.get(DialogueStateRecord,owner_key(owner))
            data=json.loads(row.state_json)
            target=next(s for s in data['sessions'] if s['session_id']==sid)
            target['last_activity_at']=time.time()-604801
            row.state_json=json.dumps(data,ensure_ascii=False)
            await session.commit()
    finally:await engine.dispose()


async def main():
    seeds=json.loads((ROOT/'tests/results/live/operations_seed.json').read_text(encoding='utf-8'))[:3]
    report={'actual_model':True,'actual_mysql':True,'actual_vite':True,'actual_sumo':True,'scenarios':[]}
    target=ROOT/'tests/results/live/sidebar_live_result.json'
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    async with httpx.AsyncClient(base_url=BASE,timeout=150) as client:
        for index,seed in enumerate(seeds):
            owner=seed['owner'];eid=seed['edge_id']
            r=await client.get('/api/sessions',params={'user_id':owner});r.raise_for_status();sid=r.json()['current_session_id']
            case={'name':['simplified_collection','real_confirmation','edit_lane_collection'][index],'user_id':owner,'session_id':sid,'steps':[]}
            report['scenarios'].append(case)
            async def chat(text=None,obj=None):
                r=await client.post('/api/chat',json={'user_id':owner,'session_id':sid,'message_id':uuid4().hex,
                    **({'text':text} if text else {'attachments':[{'resource_id':obj['id'],'type':obj['type']}]})})
                r.raise_for_status();reply=r.json();case['steps'].append({'input':text or obj,'reply':reply});save();return reply
            await chat(obj={'type':'network','id':seed['network_id']})
            original=[
                '我想生成简化路网，横向3个路口，纵向数量还没决定',
                '我想下载真实路网，bbox=[116.39,39.89,116.4,39.9]',
                f'我想修改道路 Edge ID {eid} 的车道数，新的车道数稍后提供',
            ][index]
            first=await chat(original+'，默认目录')
            assert '参数无效' not in response_text(first) and '格式连续校验失败' not in response_text(first),response_text(first)
            query=['先查询当前路网整体概况',f'先查询道路 Edge ID {eid} 的限速',f'先查询车道 Lane ID {eid}_0 的详情'][index]
            reply=await chat(query)
            assert event_seen(reply,'interrupted') and event_seen(reply,'resumed'),reply
            if index==0:
                continued=await chat('纵向3个路口，道路长度100米，每个方向2条车道')
                assert confirmed_preview(continued),response_text(continued)
            elif index==1:
                assert confirmed_preview(reply),response_text(reply)
            else:
                continued=await chat('新的车道数改为1')
                assert confirmed_preview(continued),response_text(continued)
                confirmed=await chat('确认')
                job=next(m['object'] for m in confirmed['messages'] if m.get('object'))
                start=time.monotonic()
                while True:
                    r=await client.get('/api/jobs/'+job['id'],params={'user_id':owner,'session_id':sid});r.raise_for_status()
                    status=r.json()
                    if status['status'] not in {'PENDING','RUNNING'}:break
                    assert time.monotonic()-start<120
                    await asyncio.sleep(.5)
                assert status['status']=='SUCCESS',status.get('error')
                case['native_edit_status']=status['status']
            case['passed']=True;save()

        owner='sidebar-ui-'+uuid4().hex[:8]
        async with async_playwright() as playwright:
            browser=await playwright.chromium.launch(executable_path=EDGE,headless=True)
            page=await browser.new_page(viewport={'width':1440,'height':900})
            errors=[];page.on('pageerror',lambda exc:errors.append(str(exc)))
            await page.goto(BASE)
            field=page.locator('#user-id');await field.fill(owner);await field.press('Enter')
            await expect(page.locator('.session-item')).to_have_count(1)
            assert await page.get_by_role('button',name='＋ 新建会话',exact=True).count()==1
            assert await page.locator('.clear-button,.turn-header,.turn-badge').count()==0
            async def send(text):
                await page.locator('#message-input').fill(text)
                async with page.expect_response(lambda response:response.url.endswith('/api/chat') and response.request.method=='POST',timeout=150000) as response:
                    await page.get_by_role('button',name='发送',exact=True).click()
                r=await response.value;assert r.ok,await r.text();return await browser_reply(r)
            first=await send('我想下载路网')
            old_sid=first['session_id']
            await expect(page.get_by_role('log')).to_contain_text('请选择路网类型')
            image=page.locator('.user-avatar');await expect(image).to_have_count(1)
            assert await image.evaluate('(image)=>image.complete && image.naturalWidth>0')
            sizes=await page.evaluate('''() => {
              const box=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,right:r.right,width:r.width,height:r.height}};
              return {sessions:box('.session-panel'),chat:box('.chat-card'),resources:box('.sidebar'),
                font:getComputedStyle(document.querySelector('.message-text')).fontSize,
                padding:getComputedStyle(document.querySelector('.turn-bubble')).paddingTop,
                horizontalOverflow:document.documentElement.scrollWidth>innerWidth}; }''')
            assert sizes['sessions']['right']<=sizes['chat']['x'] and sizes['chat']['right']<=sizes['resources']['x'],sizes
            assert sizes['font']=='13px' and float(sizes['padding'].replace('px',''))<=6 and not sizes['horizontalOverflow'],sizes
            await page.screenshot(path=str(ROOT/'tests/results/live/sidebar_ui.png'),full_page=True)
            await expire(owner,old_sid)
            expired=await send('我想下载路网')
            assert expired['session_id']!=old_sid
            await expect(page.locator('.session-item')).to_have_count(2)
            await expect(page.locator('.agent-markdown').last).to_be_visible()
            assert '放一放' not in await page.get_by_role('log').inner_text()
            assert await page.locator('.user-section').count()==1,'Expired session history leaked into replacement'
            new_sid=expired['session_id']
            selected=page.locator('.session-row').filter(has=page.locator('.session-item[aria-current="true"]'))
            await selected.locator('.session-delete').click()
            await page.get_by_role('button',name='确认删除',exact=True).click()
            await expect(page.locator('.session-item')).to_have_count(1)
            await page.reload();await field.fill(owner);await field.press('Enter')
            await expect(page.locator('.session-item')).to_have_count(1)
            assert new_sid not in await page.locator('.session-list').inner_text()
            r=await client.get('/api/sessions',params={'user_id':owner});r.raise_for_status()
            assert new_sid not in [s['session_id'] for s in r.json()['sessions']]
            assert not errors,errors
            report['browser']={'passed':True,'sizes':sizes,'ttl_rollover':True,'persistent_delete':True,'errors':errors}
            await browser.close()
    report['passed']=True;save();print(json.dumps({'passed':True,'scenarios':len(report['scenarios']),'browser':report['browser']}),flush=True)


if __name__=='__main__':asyncio.run(main())
