"""Opt-in check with the configured LangChain API, isolated MySQL and synthetic SUMO data."""
import asyncio
import os
import unittest
import run_isolated_mysql_suite as isolated
from test_demand_flows import DemandFlowTests
from backend.engine.builder import build_dialogue_engine


class AgentSmoke(DemandFlowTests):
    async def asyncSetUp(self):
        from backend.infrastructure.llm import get_llm
        get_llm.cache_clear()
        await super().asyncSetUp()
        self.dialogue = build_dialogue_engine(job_manager=self.manager)

    async def check_preview(self, text, expected):
        reply = await self.turn(text)
        self.assertIn(expected, reply[-1].text)
        self.assertFalse(self.state.active_task.confirmed_fingerprint)

    async def test_live_network_generation(self):
        await self.check_preview('请生成3×3简化路网，道路长度100米，每方向2车道。', '请确认')

    async def test_live_network_edit(self):
        await self.check_preview(f'将路网编号 {self.net} 中 A0A1 的车道数改为3。', '请确认路网修改参数')

    async def test_live_network_query(self):
        reply = await self.turn(f'请查询路网编号 {self.net} 的路网概况并绘制全网底图。')
        self.assertTrue(any(m.visualization and m.visualization['operation']=='network' for m in reply))
        self.assertTrue(any('路网概况：道路 48 条' in m.text for m in reply), reply[-1].text)
        self.assertIsNone(self.state.active_task)

    async def test_live_traffic_generation(self):
        await self.check_preview(f'用路网编号 {self.net} 生成从 A0A1 到 A1A2 的指定起终点车流，车辆总数为10辆，0至60秒。', '请确认车流生成参数')

    async def test_live_combined(self):
        reply = await self.turn('请查询车流 ' + self.did + ' 的车辆总数、车型分布和 OD 分布，综合分析三项结果。')
        print('combined:',[m.text[:80] for m in reply])
        self.assertTrue(reply[-1].text.startswith('综合分析'), reply[-1].text)
        self.assertNotIn('同一路径',reply[-1].text)
        self.assertIsNone(self.state.active_task)

    async def test_live_ambiguous(self):
        reply = await self.turn('我想修改车流 ' + self.did + '，让 A0A1 这条道路的车流减少一半。')
        print('ambiguity:',[m.text[:100] for m in reply])
        self.assertIn('保留全网车辆总数',reply[-1].text)
        reply = await self.turn('减少出行记录')
        self.assertEqual('scale_local',self.state.active_task.payload['operation'])
        self.assertFalse(self.state.active_task.confirmed_fingerprint)


if __name__ == '__main__':
    os.environ['TEST_DATABASE_URL'],_ = asyncio.run(isolated.allocate())
    loader=unittest.TestLoader()
    loader.testMethodPrefix='test_live_'
    results=unittest.TextTestRunner(verbosity=2).run(loader.loadTestsFromTestCase(AgentSmoke))
    raise SystemExit(not results.wasSuccessful())
