"""Exercise Vite and Edge against isolated ASGI/MySQL without writing to the live API."""
import asyncio
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect
from agent_model import reply
from dialogue_view import browser_reply
from test_demand_binding_api import WorkspaceApiCase
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key


class Composer(WorkspaceApiCase):
    async def test_compose_and_reload(self):
        self.created_rows.add((DialogueStateRecord, owner_key('local-user')))
        await self.grid(3)
        self.model.queue.extend([('list_files',{}), reply('**已收到附件**'),reply('第二次')])
        calls, errors = [], []
        release_reply = asyncio.Event()

        async def dispatch(route):
            req = route.request
            url = urlsplit(req.url)
            if url.path == '/api/chat' and req.method == 'POST':
                calls.append(req.post_data_json)
                await release_reply.wait()
            headers = {k: v for k, v in req.headers.items() if k in ('content-type','accept')}
            result = await self.client.request(req.method, url.path + '?' + url.query,
                                               headers=headers, content=req.post_data_buffer)
            if result.status_code >= 400:
                errors.append((url.path,result.status_code))
            await route.fulfill(status=result.status_code,content_type=result.headers['content-type'],body=result.content)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge',headless=True)
            try:
                page = await browser.new_page()
                page.on('pageerror',lambda error:errors.append(str(error)))
                await page.route('**/api/**',dispatch)
                await page.goto('http://127.0.0.1:5173/')
                await expect(page.locator('.add-file')).to_be_enabled()
                user = page.locator('#user-id')
                await user.fill('alice')
                await user.press('Enter')
                await page.get_by_role('button',name='添加路网',exact=True).click()
                await page.locator('#message-input').fill('这两份文件有什么用？')
                await page.locator('input[type=file]').set_input_files({
                    'name':'trips.csv','mimeType':'text/csv',
                    'buffer':b'O_lon,O_lat,D_lon,D_lat\n113,23,114,24\n'})
                send = page.get_by_role('button',name='发送',exact=True)
                await expect(send).to_be_enabled()
                await expect(page.locator('.pending-files .file-chip')).to_have_count(2)
                self.assertFalse(calls)
                try:
                    await send.click()
                    await expect(page.locator('.typing-indicator')).to_contain_text('正在思考')
                    await expect(page.locator('#message-input:placeholder-shown')).to_be_visible()
                    await expect(page.locator('.user-bubble').last).to_contain_text('这两份文件有什么用？')
                    button = await page.locator('.add-file').bounding_box()
                    icon = await page.locator('.add-file svg').bounding_box()
                    self.assertEqual(button['width'], button['height'])
                    for axis, size in [('x','width'), ('y','height')]:
                        self.assertAlmostEqual(button[axis] + button[size]/2, icon[axis] + icon[size]/2, delta=0.5)
                finally:
                    async with page.expect_response(lambda res: res.url.endswith('/api/chat')) as response:
                        release_reply.set()
                body = await browser_reply(await response.value)
                self.assertEqual(body['messages'][0]['progress']['steps'][0]['status'], 'done')
                await expect(page.locator('.agent-markdown strong')).to_have_text('已收到附件')
                steps = page.locator('.agent-progress')
                await expect(steps).to_have_count(1)
                await expect(steps.locator('ol')).not_to_be_visible()
                await steps.locator('summary').click()
                await expect(steps.locator('ol')).to_contain_text('查看会话附件')
                await steps.locator('summary').click()
                await expect(steps.locator('ol')).not_to_be_visible()
                self.assertEqual([ref['type'] for ref in calls[0]['attachments']],['network','file'])
                self.assertEqual(calls[0]['text'],'这两份文件有什么用？')
                await page.reload()
                await expect(page.locator('.add-file')).to_be_enabled()
                await user.fill('alice')
                await user.press('Enter')
                await expect(page.locator('.user-bubble .file-chip')).to_have_count(2)
                await expect(page.locator('.user-bubble')).to_contain_text('trips.csv')
                await steps.locator('summary').click()
                await expect(steps.locator('ol')).to_contain_text('查看会话附件')
                await page.get_by_role('button',name='添加路网',exact=True).click()
                await send.click()
                await expect(page.locator('.agent-markdown').last).to_have_text('第二次')
                self.assertFalse(calls[1]['text'])
                self.assertFalse(errors)
            finally:
                await browser.close()
