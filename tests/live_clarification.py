"""Opt-in checks of the provider's real questions against the visible choice contract."""
from backend.domain.interaction import numbered_choices
from backend.skill_runtime.operation_labels import AREA_LABELS, METHOD_LABELS
from test_demand_binding_api import WorkspaceApiCase


class LiveChoices(WorkspaceApiCase):
    async def check_methods(self, text, slot, labels):
        self.dialogue.agent.llm = None
        msg = await self.chat(text)
        state = await self.state()
        task = state.active_task
        self.assertIsNotNone(task, msg['text'])
        self.assertEqual(task.interaction.get('slot'), slot, msg['text'])
        shown = numbered_choices(task.interaction)
        self.assertCountEqual([item['updates'][slot] for item in shown.values()], labels.keys(), msg['text'])
        self.assertFalse(await self.manager.list_jobs('alice', session_id=self.sid))
        return shown

    async def test_real_area(self):
        shown = await self.check_methods('我想下载真实路网', 'area_mode', AREA_LABELS)
        index = next(n for n, item in shown.items() if item['updates']['area_mode'] == 'place_area')
        msg = await self.chat(str(index))
        task = (await self.state()).active_task
        self.assertEqual(task.slots.get('area_mode'), 'place_area', msg['text'])
        self.assertNotIn('location', task.slots)
        self.assertNotIn('交通分区范围', msg['text'])

    async def test_network_then_real(self):
        self.dialogue.agent.llm = None
        msg = await self.chat('我想下载路网')
        self.assertIn('真实', msg['text'])
        self.assertIn('简化', msg['text'])
        self.assertNotIn('输出目录', msg['text'])
        # Examples in a comparison are legitimate. Check for an actual request to fill a branch.
        self.assertNotRegex(msg['text'], r'(?:请提供|请指定|请告诉我|需要您提供|需要指定)[^。\n]*(?:车道数|道路长度|网格大小)|(?:车道数|道路长度|网格大小)[^。\n]*[？?]')
        self.assertIsNone((await self.state()).active_task, msg['text'])
        self.assertFalse(await self.manager.list_jobs('alice', session_id=self.sid))
        await self.check_methods('我想下载真实路网', 'area_mode', AREA_LABELS)

    async def test_traffic(self):
        await self.check_methods('我想生成车流', 'method', METHOD_LABELS)
