"""Opt-in real model + Edge + unbuffered HTTP. Build frontend first. Isolated DB only."""
import asyncio
import socket
import uvicorn
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright, expect

from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key
from backend.skill_runtime.operation_labels import AREA_LABELS
from helpers import ROOT
from test_demand_binding_api import WorkspaceApiCase


class LiveProgress(WorkspaceApiCase):
    async def test_two_turn_download(self):
        self.dialogue.agent.llm = None
        self.created_rows.add((DialogueStateRecord, owner_key('local-user')))
        self.app.mount('/', StaticFiles(directory=ROOT / 'frontend/dist', html=True))
        server = uvicorn.Server(uvicorn.Config(self.app, log_config=None, access_log=False))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            worker = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if worker.done():
                            await worker
                            self.fail('isolated server exited')
                        await asyncio.sleep(0.05)
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(channel='msedge', headless=True)
                    try:
                        page = await browser.new_page(viewport={'width': 1500, 'height': 940})
                        await page.goto(f'http://127.0.0.1:{port}/')
                        await expect(page.locator('.add-file')).to_be_enabled()
                        field = page.locator('#message-input')
                        send = page.get_by_role('button', name='发送', exact=True)
                        answers = page.locator('.agent-markdown')
                        await field.fill('我想下载路网')
                        await send.click()
                        await expect(answers).to_have_count(1, timeout=180000)
                        await expect(answers.first).to_contain_text('简化')
                        await expect(answers.first).to_contain_text('真实')
                        await field.fill('我想下载真实路网')
                        await send.click()
                        live = page.locator('.typing-indicator .agent-progress')
                        await expect(live).to_be_visible(timeout=90000)
                        await expect(answers).to_have_count(1)
                        await live.locator('summary').click()
                        await expect(live.locator('li').first).to_be_visible()
                        await expect(answers).to_have_count(2, timeout=180000)
                        await expect(answers.last.locator('ol > li')).to_have_count(6)
                        for label in AREA_LABELS.values():
                            await expect(answers.last).to_contain_text(label)
                        await expect(answers.last).to_contain_text('矩形')
                        await expect(answers.last).not_to_contain_text('生成圆形区域')
                        trace = page.locator('.agent-progress').last
                        await expect(trace.locator('ol')).not_to_be_visible()
                        await trace.locator('summary').click()
                        await expect(trace.locator('ol')).to_contain_text('6 项可选')
                        await page.screenshot(path=ROOT / 'tests/results/download-progress.png')
                    finally:
                        await browser.close()
            finally:
                server.should_exit = True
                await asyncio.wait_for(worker, timeout=15)
