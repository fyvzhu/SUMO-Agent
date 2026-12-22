"""Exercise the user's running Vite/Uvicorn via a new, uniquely named test owner."""
from dialogue_view import browser_reply, response_text, confirmed_preview
import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

import httpx
from playwright.async_api import async_playwright, expect
from helpers import ROOT
from backend.config.config import settings

BASE='http://127.0.0.1:5174'
OWNER='flow-check-'+uuid4().hex[:9]
HERE=ROOT/'tests/results'/OWNER
HERE.mkdir(parents=True)
REPORT={'owner':OWNER,'frontend':BASE,'turns':[],'browser_errors':[]}
def save():
    (HERE/'result.json').write_text(json.dumps(REPORT,ensure_ascii=False,indent=2),encoding='utf8')


async def main(scenario=None):
    async with httpx.AsyncClient(base_url=BASE,timeout=150,trust_env=False) as client,async_playwright() as pw:
        session=await client.post('/api/sessions',json=dict(user_id=OWNER))
        session.raise_for_status()
        sid=session.json()['session_id']
        REPORT['session']=sid
        identity=dict(user_id=OWNER,session_id=sid)
        print(OWNER,sid,flush=True)
        browser=await pw.chromium.launch(executable_path=r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',headless=True)
        page=await browser.new_page(viewport=dict(width=1440,height=950))
        page.on('pageerror',lambda error: REPORT['browser_errors'].append(str(error)))
        await page.goto(BASE)
        field=page.locator('#message-input')
        await expect(field).to_be_enabled(timeout=20000)
        await page.locator('#user-id').fill(OWNER)
        await page.locator('#user-id').press('Enter')
        await expect(page.locator('.session-item').filter(has_text='session_001')).to_have_count(1,timeout=20000)
        async def say(text):
            await expect(field).to_be_enabled(timeout=20000)
            await field.fill(text)
            async with page.expect_response(lambda r:r.url.endswith('/api/chat') and r.request.method=='POST',timeout=150000) as response:
                await page.get_by_role('button',name='发送',exact=True).click()
            answer=await response.value
            assert answer.status==200,(answer.status,await answer.text())
            body=await browser_reply(answer)
            assert body['session_id']==sid
            REPORT['turns'].append({'text':text,'answer':body})
            save()
            words=response_text(body)
            print(text[:55],words[:92].replace('\n',' '),flush=True)
            await expect(field).to_be_enabled(timeout=20000)
            assert not await page.locator('.flow-controls button, .confirm-submit, .directory-form').count()
            return words

        def confirmed(path=None):
            answer=REPORT['turns'][-1]['answer']
            assert confirmed_preview(answer),answer
            directory=answer['messages'][-1]['interaction'].get('directory')
            assert directory == (str(path) if path else None), answer

        async def complete():
            await say('确认')
            obj=next(m['object'] for m in REPORT['turns'][-1]['answer']['messages'] if (m.get('object') or {}).get('type')=='job')
            start=time.monotonic()
            while True:
                r=await client.get('/api/jobs/'+obj['id'],params=identity)
                r.raise_for_status()
                job=r.json()
                if job['status'] not in {'PENDING','RUNNING'}:break
                assert time.monotonic()-start<120
                await asyncio.sleep(.5)
            assert job['status']=='SUCCESS',job.get('error')
            directory=Path(job['directory'])
            await expect(page.locator('[data-interaction="job_result"] .agent-markdown').last).to_be_visible(timeout=190000)
            resource=(await client.get('/api/networks/'+job['network_id'],params=identity)).json()
            filename=resource['filename']
            assert (directory/filename).exists(),(directory,filename)
            REPORT.setdefault('files',[]).append(str(directory/filename))
            save()
            return directory/filename

        try:
            if scenario:
                await scenario(page,say,complete)
            else:
                msg=await say('请生成3×3的简化路网，相邻路口距离200米，每方向2车道，默认目录')
                confirmed()
                await page.screenshot(path=str(HERE/'confirmation.png'))
                src=await complete()
                assert src.parent.parent.name.startswith('session_001_')
                original=src.read_bytes()
                edge=next(e.get('id') for e in ET.fromstring(original).findall('edge') if not e.get('id').startswith(':'))
                local=settings.input_directories[0]/OWNER/'路网 示例.net.xml'
                local.parent.mkdir(parents=True)
                local.write_bytes(original)
                msg=await say('请查询 '+str(local)+' 的路网概况')
                assert msg and not confirmed_preview(REPORT['turns'][-1]['answer'])
                msg=await say(f'请将路网 {local} 的 Edge ID {edge} 限速改为30公里每小时，默认目录')
                assert '30' in msg and edge in msg, msg
                confirmed()
                chosen=HERE/'指定 输出'
                await say(str(chosen))
                confirmed(chosen)
                await say('使用默认目录')
                confirmed()
                edit=await complete()
                assert edit.parent.parent==src.parent.parent and edit.parent!=src.parent and edit.parent!=local.parent and local.read_bytes()==original and edit!=local
                assert not chosen.exists()
                msg=await say(f'使用 {edit} 生成随机车流，车辆总数3辆，时段0到60秒，输出到 {chosen}')
                confirmed(chosen)
                await say('取消')
                assert not chosen.exists()
                msg=await say(f'请修改 {src} 的 Edge ID {edge} 限速为25公里每小时，输出到 {chosen}')
                confirmed(chosen)
                edit2=await complete()
                assert edit2.parent==chosen and src.read_bytes()==original
                msg=await say('请上传本地路网查询路网概况')
                await expect(page.locator('.add-file:enabled')).to_have_count(1,timeout=10000)
                async with page.expect_response(lambda r:r.url.endswith('/api/uploads'),timeout=190000) as upload:
                    await page.locator('input[type=file]:enabled').set_input_files(str(src))
                r=await upload.value
                assert r.status==200 and (await r.json())['resource_id']
                await say('查询这份附件的路网概况')
                REPORT['upload_query']=True
                card=page.locator('.sidebar-card').filter(has_text=edit.name)
                await expect(card).to_have_count(1,timeout=10000)
                await card.get_by_role('button',name='添加路网').click()
                await expect(page.locator('.pending-files')).to_contain_text(edit.name)
                msg=await say('用刚才发送的路网生成随机车流，车辆总数3辆，时段0到60秒，默认目录')
                confirmed(chosen)
                route=await complete()
                assert route.parent.parent==src.parent.parent
                await page.locator('#tab-demand').click()
                card=page.locator('.sidebar-card').filter(has_text=route.name)
                await card.locator('summary').click()
                async with page.expect_download() as download:
                    await card.get_by_role('button',name='车流路线 .rou.xml',exact=False).click()
                downloaded = await download.value
                await downloaded.save_as(str(HERE/'download.rou.xml'))
                assert route.read_bytes()==(HERE/'download.rou.xml').read_bytes()
                REPORT['sidebar_send_and_download']=True
            assert not REPORT['browser_errors']
            REPORT['passed']=True
            print('passed',flush=True)
        finally:
            save()
            await page.screenshot(path=str(HERE/'end.png'))
            await browser.close()


if __name__=='__main__':
    asyncio.run(main())
