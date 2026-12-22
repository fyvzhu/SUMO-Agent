"""Opt-in real browser, provider and isolated DB regression for five specialty conversations."""

import asyncio
import json
import socket
import uvicorn
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright, expect
from test_demand_binding_api import WorkspaceApiCase
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key
from backend.domain.interaction import numbered_choices
from backend.agent.context_builder import operation
from helpers import ROOT

cases = {
    'nq': ['我想查询路网', '路网', '我想看路网整体概况'],
    'ne': ['我想修改路网', '路网', '我想修改道路限速'],
    'tg': ['我想生成车流', '路网', '我想生成随机车流'],
    'tq': ['我想查询车流', '车流', '我想查车辆总数'],
    'te': ['我想修改车流', '车流', '我想把整体车流增加20%'],
}
out = ROOT / 'tests/results/verified-dialogue'
out.mkdir(exist_ok=True)


class Check(WorkspaceApiCase):
    async def test_query_network(self):
        await self.check('nq', 9, 'network-query-skill', 'summary')

    async def test_edit_network(self):
        await self.check('ne', 8, 'network-edit-skill', 'set_speed')

    async def test_generate_traffic(self):
        await self.check('tg', 7, 'traffic-generation-skill', 'random')

    async def test_query_traffic(self):
        await self.check('tq', 7, 'traffic-query-skill', 'vehicle_total')

    async def test_edit_traffic(self):
        await self.check('te', 6, 'traffic-edit-skill', 'scale_global')

    async def check(self, key, count, skill, op):
        first, asset, last = cases[key]
        self.created_rows.add((DialogueStateRecord, owner_key('local-user')))
        self.dialogue.agent.llm = None
        nid, _ = await self.grid(3)
        if asset == '车流':
            await self.demand(nid, 12)
        self.app.mount('/', StaticFiles(directory=ROOT / 'frontend/dist', html=True))
        server = uvicorn.Server(uvicorn.Config(self.app, log_config=None, access_log=False))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            worker = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(15):
                    while not server.started:
                        await asyncio.sleep(0.1)
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(channel='msedge', headless=True)
                    try:
                        page = await browser.new_page(viewport={'width': 1520, 'height': 1160})
                        await page.goto(f'http://127.0.0.1:{port}/')
                        await expect(page.locator('.add-file')).to_be_enabled()
                        user = page.locator('#user-id')
                        await user.fill('alice')
                        await user.press('Enter')
                        if asset == '车流':
                            await page.get_by_role('tab', name='车流', exact=True).click()
                        add = page.get_by_role('button', name='添加' + asset, exact=True).first
                        await expect(add).to_be_visible(timeout=15000)
                        report = []

                        async def turn(text, attach=False):
                            if attach:
                                await add.click()
                            field = page.locator('#message-input')
                            await field.fill(text)
                            async with page.expect_response(
                                lambda r: r.url.endswith('/api/chat'), timeout=30000
                            ) as wait:
                                await page.get_by_role('button', name='发送', exact=True).click()
                            assert (await wait.value).ok
                            await expect(
                                page.locator('.agent-markdown, .bot-bubble [role=alert]')
                            ).to_have_count(len(report) + 1, timeout=195000)
                            await expect(field).to_be_enabled(timeout=15000)
                            r = await self.client.get(
                                '/api/chat/history', params={'user_id': 'alice', 'session_id': self.sid}
                            )
                            msg = r.json()['messages'][-1]
                            task = (await self.state()).active_task
                            entry = dict(
                                input=text,
                                attached=asset if attach else '',
                                reply=msg.get('text'),
                                trace=msg.get('progress'),
                                skill=task.skill if task else None,
                                op=operation(task) if task else None,
                                slot=task.interaction.get('slot') if task else None,
                                choices=(
                                    [item['label'] for item in numbered_choices(task.interaction).values()]
                                    if task
                                    else []
                                ),
                                linked=bool(task and task.slots.get('network_id')),
                                demand=bool(task and task.slots.get('demand_id')),
                            )
                            if msg.get('progress'):
                                box = page.locator('.agent-progress').last
                                await box.locator('summary').click()
                                await expect(box.locator('ol')).to_be_visible()
                                entry['expanded'] = await box.locator('li').count()
                            report.append(entry)
                            (out / (key + '.json')).write_text(
                                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8'
                            )
                            await page.screenshot(path=out / f'{key}-{len(report)}.png')
                            if msg.get('progress'):
                                await box.locator('summary').click()
                            print(
                                key,
                                len(report),
                                entry['skill'],
                                entry['op'],
                                len(entry['choices']),
                                flush=True,
                            )

                        await turn(first)
                        if key != 'tg':
                            await turn('用这份' + asset, True)
                        await turn(last, key == 'tg')
                        for item in report:
                            self.assertTrue(item['reply'], item)
                            self.assertNotIn('resource_id', item['reply'])
                        self.assertEqual(report[0]['skill'], skill)
                        self.assertEqual(len(report[0]['choices']), count)
                        if key != 'tg':
                            self.assertEqual(report[1]['skill'], skill)
                            self.assertTrue(report[1]['linked' if asset == '路网' else 'demand'])
                        if key in ('tq', 'nq'):
                            self.assertIsNone((await self.state()).active_task)
                            if key == 'tq':
                                self.assertIn('12', report[-1]['reply'])
                            else:
                                self.assertIn('48', report[-1]['reply'])
                        else:
                            if key in ('ne', 'tg'):
                                self.assertNotIn('默认目录', report[-1]['reply'])
                            if key == 'te':
                                self.assertAlmostEqual((await self.state()).active_task.slots['factor'], 1.2)
                            self.assertEqual(report[-1]['op'], op)
                            self.assertTrue(report[-1]['linked'])

                    finally:
                        await browser.close()
            finally:
                server.should_exit = True
                await asyncio.wait_for(worker, timeout=20)
