"""Exercise the user's running Vite/Uvicorn via a new, uniquely named test owner."""
import asyncio
import hashlib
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
            body=await answer.json()
            assert body['session_id']==sid
            REPORT['turns'].append({'text':text,'answer':body})
            save()
            words='\n'.join(m.get('text') or '' for m in body['messages'])
            print(text[:55],words[:92].replace('\n',' '),flush=True)
            await expect(field).to_be_enabled(timeout=20000)
            assert not await page.locator('.flow-controls button, .confirm-submit, .directory-form').count()
            return words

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
            assert '保存位置：' in job['notification']
            directory=Path(job['notification'].split('保存位置：')[1].splitlines()[0])
            await expect(page.get_by_role('log')).to_contain_text(job['notification'].splitlines()[0],timeout=15000)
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
                msg=await say('请生成3×3的简化路网，相邻路口距离200米，每方向2车道')
                assert msg.count('如需指定输出目录')==1 and '请确认路网生成参数' in msg and '如需更改输出目录' not in msg
                await page.screenshot(path=str(HERE/'confirmation.png'))
                src=await complete()
                assert src.parent.parent.name.startswith('session_001_')
                original=src.read_bytes()
                edge=next(e.get('id') for e in ET.fromstring(original).findall('edge') if not e.get('id').startswith(':'))
                local=settings.input_directories[0]/OWNER/'路网 示例.net.xml'
                local.parent.mkdir(parents=True)
                local.write_bytes(original)
                msg=await say('请查询 '+str(local)+' 的路网概况')
                assert '路网概况' in msg and '如需指定' not in msg
                msg=await say(f'请将路网 {local} 的 Edge ID {edge} 限速改为30公里每小时')
                assert '新限速：30 km/h' in msg and 'speed_kmh' not in msg,msg
                assert '请确认路网修改' in msg and '如需指定输出目录' in msg and '原路网所在目录' not in msg,msg
                chosen=HERE/'指定 输出'
                assert str(chosen) in await say(str(chosen))
                assert 'session_001_' in await say('使用默认目录')
                edit=await complete()
                assert edit.parent.parent==src.parent.parent and edit.parent!=src.parent and edit.parent!=local.parent and local.read_bytes()==original and edit!=local
                assert not chosen.exists()
                msg=await say(f'使用 {edit} 生成随机车流，车辆总数3辆，时段0到60秒，输出到 {chosen}')
                assert '请确认车流生成参数' in msg and str(chosen) in msg and '如需指定' not in msg,msg
                await say('取消')
                assert not chosen.exists()
                msg=await say(f'请修改 {src} 的 Edge ID {edge} 限速为25公里每小时，输出到 {chosen}')
                assert '请确认路网修改' in msg and '如需指定' not in msg and str(chosen) in msg,msg
                edit2=await complete()
                assert edit2.parent==chosen and src.read_bytes()==original
                msg=await say('请上传本地路网查询路网概况')
                assert '文件路径' in msg,msg
                await expect(page.locator('.upload-button:enabled')).to_have_count(1,timeout=10000)
                async with page.expect_response(lambda r:r.url.endswith('/api/uploads'),timeout=30000) as upload:
                    await page.locator('input[type=file]:enabled').set_input_files(str(src))
                r=await upload.value
                assert r.status==200 and '路网概况' in await r.text()
                REPORT['upload_query']=True
                card=page.locator('.sidebar-card').filter(has_text=edit.name)
                await expect(card).to_have_count(1,timeout=10000)
                async with page.expect_response(lambda r:r.url.endswith('/api/chat')) as sent:
                    await card.get_by_role('button',name='发送路网').click()
                assert (await sent.value).status==200
                msg=await say('用刚才发送的路网生成随机车流，车辆总数3辆，时段0到60秒')
                assert '请确认车流生成参数' in msg and edit.name in msg,msg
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
