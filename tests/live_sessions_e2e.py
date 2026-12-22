"""Real model, Vite, MySQL, SUMO and Edge session/isolation/layout verification."""
from dialogue_view import response_text, confirmed_preview, event_seen
import asyncio,json,os,time
from pathlib import Path
from uuid import uuid4
import httpx
from playwright.async_api import async_playwright,expect

ROOT=Path(__file__).resolve().parents[1]
BASE='http://127.0.0.1:5176'
EDGE=r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'

async def main():
    owner='session-live-'+uuid4().hex[:10]
    report={'owner':owner,'actual_model':True,'actual_mysql':True,'actual_sumo':True,'steps':[]}
    target=ROOT/'tests/results/live/sessions_live_result.json'
    async with httpx.AsyncClient(base_url=BASE,timeout=150) as client:
        async def create():
            r=await client.post('/api/sessions',json={'user_id':owner});r.raise_for_status();return r.json()['session_id']
        async def chat(sid,text,mid=None):
            r=await client.post('/api/chat',json={'user_id':owner,'session_id':sid,'message_id':mid or uuid4().hex,'text':text})
            r.raise_for_status();data=r.json();report['steps'].append({'session_id':sid,'text':text,'reply':data})
            target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return data
        a=await create()
        reply=await chat(a,'我想下载路网')
        assert reply['messages'][-1]['text'] and not reply['messages'][-1].get('upload'),reply
        reply=await chat(a,'生成3×3的简化路网，道路长度100米，每个方向2条车道，默认目录')
        assert confirmed_preview(reply),response_text(reply)
        mid=uuid4().hex;reply=await chat(a,'确认',mid)
        obj=next(m['object'] for m in reply['messages'] if m.get('object'))
        assert await chat(a,'确认',mid)==reply
        started=time.monotonic()
        while True:
            r=await client.get('/api/jobs/'+obj['id'],params={'user_id':owner,'session_id':a});r.raise_for_status();job=r.json()
            if job['status'] not in {'PENDING','RUNNING'}:break
            assert time.monotonic()-started<120
            await asyncio.sleep(.5)
        assert job['status']=='SUCCESS',job.get('error')
        paths=list(Path(os.environ['OUTPUT_ROOT']).glob(f'{owner}__*/session_001_*/output_*/*.net.xml'))
        assert paths,'Output session directory missing'
        report['session_output_path']=str(paths[0].relative_to(Path(os.environ['OUTPUT_ROOT'])))
        reply=await chat(a,'我想下载路网')
        reply=await chat(a,'查询路网 '+job['network_id']+' 的路网概况')
        assert event_seen(reply,'interrupted') and event_seen(reply,'resumed'),reply
        assert '路网概况' in response_text(reply),reply
        report['pause_query_resume_generation']=True
        b=await create();reply=await chat(b,'我想下载路网')
        assert reply['messages'][-1]['text'] and not reply['messages'][-1].get('upload'),reply
        r=await client.get('/api/networks',params={'user_id':owner,'session_id':b});r.raise_for_status();assert not r.json()['networks']
        reply=await chat(b,'我想进行路网查询')
        assert reply['messages'][-1]['text'] and not reply['messages'][-1].get('object'),reply
        reply=await chat(a,'我想查询路网信息 '+job['network_id']+' 的概况')
        assert '路网概况' in response_text(reply),reply
        report['query_phrasings_route']=True
        for phrase in ('我想修改路网','我想进行路网修改'):
            reply=await chat(a,phrase+' '+job['network_id'])
            assert reply['messages'][-1]['interaction']['kind']=='choice',reply
            await chat(a,'取消')
        report['edit_phrasings_route']=True
        history=await client.get('/api/chat/history',params={'user_id':owner,'session_id':b})
        assert '3×3' not in history.text
        report['isolated_history_and_resources']=True
        # Inspect the real Vue page in installed headless Edge.
        async with async_playwright() as playwright:
            browser=await playwright.chromium.launch(executable_path=EDGE,headless=True)
            page=await browser.new_page(viewport={'width':1440,'height':900},device_scale_factor=1)
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            await page.goto(BASE)
            await expect(page.locator('#message-input')).to_be_enabled(timeout=20000)
            field=page.locator('#user-id');await field.fill(owner);await field.press('Enter')
            await expect(page.locator('.session-item')).to_have_count(2,timeout=20000)
            await page.locator('.session-item').filter(has_text='session_001').click()
            await expect(page.get_by_role('log')).to_contain_text('路网概况')
            await page.get_by_role('button',name='＋ 新建会话',exact=True).click()
            await expect(page.locator('.session-item')).to_have_count(3)
            await expect(page.locator('.message-text')).to_have_count(0)
            await page.locator('#message-input').fill('我想下载路网')
            await page.get_by_role('button',name='发送',exact=True).click()
            await expect(page.locator('.agent-markdown').last).to_be_visible(timeout=150000)
            assert '放一放' not in await page.get_by_role('log').inner_text()
            sizes=await page.evaluate('''() => ({font:getComputedStyle(document.querySelector('.message-text')).fontSize,
                title:getComputedStyle(document.querySelector('h1')).fontSize,
                controls:document.querySelector('.controls').getBoundingClientRect().height,
                messages:document.querySelector('.messages').getBoundingClientRect().height})''')
            assert sizes['font']=='13px' and sizes['title']=='16px' and sizes['controls']<60 and sizes['messages']>600,sizes
            await page.screenshot(path=str(ROOT/'tests/results/live/sessions_ui.png'),full_page=True)
            async def send(text):
                await page.locator('#message-input').fill(text)
                await page.get_by_role('button',name='发送',exact=True).click()
            await send('生成3×3的简化路网，道路长度100米，每个方向2条车道，默认目录')
            await expect(page.locator('[data-interaction="confirm"] .agent-markdown').last).to_be_visible(timeout=190000)
            chosen=ROOT/'tests/results/flow_refactor'/('browser-'+uuid4().hex)
            await send(str(chosen))
            await expect(page.locator('.bot-section').last).to_contain_text(str(chosen))
            await send('使用默认目录')
            await expect(page.locator('.bot-section').last).not_to_contain_text(str(chosen))
            await send('取消')
            await expect(page.locator('.bot-section').last).to_contain_text('取消')
            assert not chosen.exists()
            await send('我想上传本地路网，查询路网概况')
            await expect(page.locator('.add-file')).to_be_enabled(timeout=60000)
            await page.locator('input[type=file]').set_input_files(str(paths[0]))
            await send('请查询这份附件的路网概况')
            await expect(page.locator('.agent-markdown').last).to_contain_text('路网',timeout=180000)
            await expect(page.locator('.sidebar')).to_contain_text(paths[0].name,timeout=10000)
            report['directory_apply_reset_cancel']=True
            report['uploaded_network_query']=True
            assert not errors,errors
            report['browser']={'passed':True,'sizes':sizes,'errors':errors}
            await browser.close()
    report['passed']=True;target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='steps'}),flush=True)

if __name__=='__main__':asyncio.run(main())
