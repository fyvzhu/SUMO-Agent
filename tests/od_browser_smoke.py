"""Isolated Edge check with the compiled Vue app, test planner, real Flow/API and SUMO."""
from pathlib import Path
from urllib.parse import unquote, urlsplit
from playwright.async_api import async_playwright, expect
import test_demand_binding_api as fixture
from test_network_operations_flow import Planner

DIST = Path(__file__).resolve().parents[1]/'frontend/dist'


class BrowserOD(fixture.DemandBindingApi):
    async def test_od_browser(self):
        await self.check_browser(batch=False)

    async def test_batch_browser(self):
        await self.check_browser(batch=True)

    async def check_browser(self, batch):
        source,_ = await self.grid(3)
        params = dict(network_id=source)
        if not batch:
            params.update(method='od_pair',origin='bottom0A0',destination='C2top2',end=180)
        self.dialogue.turn_planner = Planner('traffic_generation', [params, dict(method='detector')])
        async def route_request(route):
            request=route.request
            url=urlsplit(request.url)
            if not url.path.startswith('/api/'):
                target=(DIST/(unquote(url.path).lstrip('/') or 'index.html')).resolve()
                if target.is_relative_to(DIST) and target.is_file():
                    return await route.fulfill(path=target)
                return await route.abort()
            if url.path=='/api/jobs':
                return await route.fulfill(json={'jobs':await self.manager.list_jobs('alice',session_id=self.sid)})
            if url.path=='/api/networks':
                return await route.fulfill(json={'networks':await self.manager.list_networks('alice',session_id=self.sid)})
            if url.path=='/api/uploads':
                body = request.post_data_buffer.replace(b'local-user',b'alice')
                response = await self.client.post(url.path,content=body, headers={'content-type':request.headers['content-type']})
                return await route.fulfill(status=response.status_code,json=response.json())
            query=url.query.replace('user_id=local-user','user_id=alice')
            data=request.post_data_json if request.post_data else None
            if data:
                data['user_id']='alice'
            response=await self.client.request(request.method,url.path+'?'+query,json=data)
            await route.fulfill(status=response.status_code,json=response.json())

        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel='msedge',headless=True)
            try:
                page=await browser.new_page(viewport={'width':1500,'height':950})
                errors=[]
                page.on('pageerror',lambda err:errors.append(str(err)))
                await page.route('**/*',route_request)
                await page.goto('https://od.test/')
                async def send(text):
                    await page.locator('#message-input').fill(text,timeout=8000)
                    await page.locator('.composer button').click()
                if batch:
                    await send('生成车流')
                    await expect(page.locator('body')).to_contain_text('指定起终点（Edge ID）')
                    await send('2')
                    async with page.expect_file_chooser(timeout=5000) as upload:
                        await page.locator('button.upload-button').last.click(timeout=5000)
                    await (await upload.value).set_files(dict(name='edge.csv',mimeType='text/csv',
                        buffer=b'origin_edge,destination_edge,begin,end,vehicle_count\nbottom0A0,C2top2,0,120,4\nleft1A1,C1right1,60,180,3\n'))
                    await expect(page.locator('body')).to_contain_text('车辆总数：7 辆')
                    await expect(page.locator('body')).to_contain_text('输入文件：edge.csv')
                else:
                    await send('指定起终点 bottom0A0 到 C2top2，持续180秒')
                    await expect(page.locator('body')).to_contain_text('车辆总数或小时流率')
                    await send('每小时60辆')
                    await expect(page.locator('body')).to_contain_text('小时流率：60 辆/小时')
                await send('确认')
                await page.locator('#tab-demand').click()
                card=page.locator('#resource-list .sidebar-card').filter(has_text='指定起终点（Edge ID）').first
                if batch:
                    await expect(card).to_contain_text('2 组 OD',timeout=15000)
                    await expect(card).to_contain_text('计划车辆 7')
                else:
                    await expect(card).to_contain_text('bottom0A0 → C2top2',timeout=15000)
                    await expect(card).to_contain_text('小时流率：60 辆/小时')
                    await expect(card).to_contain_text('计划车辆 3')
                await expect(page.locator('body')).not_to_contain_text('请选择车流程度')
                await expect(page.locator('body')).to_contain_text('车流已生成并通过必要校验',timeout=10000)
                self.assertTrue(await page.evaluate('Array.from(document.images).every(img => img.naturalWidth > 0)'))
                self.assertFalse(errors,errors)
                await page.screenshot(path=str(Path(__file__).with_name('edge-browser.png' if batch else 'od-browser.png')))
                if batch:
                    await self.check_next_generation(page, send)
                    self.assertFalse(errors, errors)
            finally:
                await browser.close()

    async def check_next_generation(self, page, send):
        body = page.locator('body')
        active = page.locator('button.upload-button:enabled')

        async def upload_files(*parts):
            await expect(active).to_have_count(1)
            async with page.expect_file_chooser(timeout=5000) as event:
                await active.click()
            chooser = await event.value
            self.assertTrue(chooser.is_multiple())
            await chooser.set_files([dict(name=name, mimeType='text/csv', buffer=data) for name, data in parts])

        await send('再使用道路检测器流量生成车流')
        await expect(body).to_contain_text('请选择本次生成车流使用的路网')
        await expect(active).to_have_count(1)
        await send('1')
        await expect(body).to_contain_text('检测器计数 · 待提供')
        await upload_files(fixture.FILES['counts'], ('bad.csv', b'wrong\\n1\\n'))
        await expect(body).to_contain_text('未接收以下文件')
        await expect(body).to_contain_text('检测器计数 · 已提供')
        await expect(body).to_contain_text('检测器位置映射 · 待提供')
        await send('确认')
        await expect(body).to_contain_text('本次未提交')
        await upload_files(fixture.FILES['detectors'])
        await expect(body).to_contain_text('方式：道路检测器流量')
        await expect(active).to_have_count(0)
        await send('确认')
        await expect(page.get_by_text('车流已生成并通过必要校验', exact=False)).to_have_count(2,timeout=20000)
        self.assertEqual(2, len(await self.manager.list_traffic('alice',self.sid)))
