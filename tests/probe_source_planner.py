"""Opt-in real-planner check. Only synthetic fixtures from the isolated DB are used."""
import test_demand_binding_api as fixtures
from backend.plan.planner import TurnPlanner


class LiveSelection(fixtures.DemandBindingApi):
    async def test_repeated_tasks(self):
        a, _ = await self.grid(3)
        b, _ = await self.grid(4)
        da, db = await self.demand(a, 3), await self.demand(b, 8)
        self.dialogue.turn_planner = TurnPlanner()
        await self.chat(obj={'type':'demand','id':da})
        first = await self.chat('我想查询车流总数')
        self.assertIn('车辆总数：3 辆', first['text'])
        second = await self.chat('我想查询车流')
        self.assertEqual('source_demand', (second.get('upload') or {}).get('role'),second['text'][:90])
        await self.chat(obj={'type':'network','id':b})
        menu = await self.chat(obj={'type':'demand','id':db})
        self.assertIn('请选择车流查询内容',menu['text'])
        result = await self.chat('车型分布')
        self.assertIn('8 辆',result['text'])
        again = await self.chat('继续查询这份车流的车辆总数')
        self.assertIn('车辆总数：8 辆',again['text'])
        for text, role in [
            ('我想查询车流总数','source_demand'), ('我想修改车流','source_demand'),
            ('我想生成车流','source_network'), ('我想查询路网','source_network'),
            ('我想修改路网','source_network'),
        ]:
            with self.subTest(text=text):
                msg = await self.chat(text)
                if text == '我想生成车流' and '请选择车流生成方式' in msg['text']:
                    msg = await self.chat('随机车流')
                print('SELECTION',text,msg['text'][:42],flush=True)
                await self.chat('取消')
                self.assertEqual(role, (msg.get('upload') or {}).get('role'), msg['text'][:90])
