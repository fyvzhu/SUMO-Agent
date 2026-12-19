"""Opt-in real configured planner against synthetic SUMO resources in an isolated MySQL DB."""
import asyncio
import os
import unittest
from xml.etree import ElementTree as ET
from run_isolated_mysql_suite import allocate
import test_demand_flows as fixtures
from backend.domain.messages import FocusedObject, UserMessage, MessageType
from backend.engine.builder import build_dialogue_engine


class LiveDemand(fixtures.JobCase):
    turn = fixtures.DemandFlowTests.turn

    async def asyncSetUp(self):
        # Use the same isolated job and generated-network setup as the offline integration suite.
        await super().asyncSetUp()
        self.manager.skill_runtime=fixtures.SkillRuntime(fixtures.ROOT/'backend/sumo_skills',timeout_seconds=60)
        self.state=fixtures.DialogueState('alice')
        self.sid=self.state.new_session().session_id
        j=await self.manager.submit_network('alice',dict(network_type='simplified',nx=3,ny=3,road_length_m=100,lanes=2),'net',session_id=self.sid)
        await self.manager._tasks[j['id']]
        j=await self.manager.submit_traffic('alice',dict(method='od_pair',network_id=j['network_id'],origin='left1A1',destination='C1right1',vehicle_count=10,end=60),'od',session_id=self.sid)
        await self.manager._tasks[j['id']]
        self.did=j['network_id']
        path=await self.manager.artifact('alice',self.did,'routes',session_id=self.sid)
        self.vid=ET.parse(path).find('vehicle').get('id')
        self.dialogue=build_dialogue_engine(job_manager=self.manager)

    async def test_od_direct_and_clarified(self):
        async def focus():
            self.state=fixtures.DialogueState('alice')
            self.state.new_session().session_id=self.sid
            self.state.current_session_id=self.sid
            await self.dialogue.handle_dialogue(self.state, UserMessage(
                'alice', fixtures.uuid4().hex, MessageType.OBJECT,
                object=FocusedObject(type='demand', id=self.did), session_id=self.sid))

        await focus()
        msg=(await self.turn('给这份车流增加200辆从 A0A1 到 A1A2 的公交车，在600秒至1800秒发车'))[-1]
        self.assertIn('条件泊松', msg.text)
        payload=self.state.active_task.payload.copy()
        self.assertEqual(('adjust_od','increase','A0A1','A1A2',200,600,1800,'bus'),
                         tuple(payload[k] for k in ('operation','direction','origin','destination','count','begin','end','vehicle_class')))
        await focus()
        for text, expected in [('我想修改这份车流','traffic_edit_operation'),('2','direction'),
                               ('增加','origin'),('从 A0A1 到 A1A2','vehicle_count'),('200辆','begin'),
                               ('600秒至1800秒','vehicle_class')]:
            msg=(await self.turn(text))[-1]
            self.assertEqual(expected, (self.state.active_task.interaction or {}).get('slot'), msg.text)
        msg=(await self.turn('公交车'))[-1]
        self.assertIn('条件泊松', msg.text)
        self.assertEqual(payload,self.state.active_task.payload)

    async def test_live(self):
        for kind,text in [
            ('heatmap','查看当前车流的基本信息'),('donut','这份车流中，小汽车和货车分别占多少？'),
            ('bars','每15分钟统计一次这份车流的发车数量'),('od','这份车流哪些起终点的车辆最多？'),
            ('edge','这份车流有多少辆车经过 A1B1 道路？'),('route',f'查看这份车流中车辆 {self.vid} 的完整路线'),
            ('turns','这份车流在 B1 路口西进口的转向比例是多少？'),
            ('adjust_vehicles','在现有车流中增加2辆乘用车'),
            ('adjust_od','在现有车流中追加3辆从 A0A1 到 A1A2 的公交车，900秒至1800秒出发'),
            ('adjust_vehicles','从当前车流中减少2辆乘用车'),
            ('adjust_od','将现有车流中从 left1A1 到 C1right1、0秒到60秒出发的乘用车减少3辆'),
            ('scale_global','将当前车流增加30%'),('scale_local','将当前车流中经过 A1B1 的车辆减少20%'),
            ('redistribute_vehicle_mix','把当前车流重新分配为70%乘用车、20%货车和10%公交车'),
            ('reroute','让当前车流中一半经过 A1B1 道路的车辆尝试绕行')
        ]:
            with self.subTest(kind=kind):
                self.state=fixtures.DialogueState('alice')
                self.state.new_session().session_id=self.sid
                self.state.current_session_id=self.sid
                await self.dialogue.handle_dialogue(self.state,UserMessage(
                    'alice',fixtures.uuid4().hex,MessageType.OBJECT,
                    object=FocusedObject(type='demand',id=self.did),session_id=self.sid))
                result=(await self.turn(text))[-1]
                print(kind,(result.chart or {}).get('kind'),str(result.text)[:130],flush=True)
                if result.chart:
                    self.assertEqual(kind,result.chart['kind'])
                    continue
                task=self.state.active_task
                self.assertTrue(task and task.step_id=='confirm',result.text)
                self.assertEqual(kind,task.payload['operation'])
                job=(await self.turn('确认'))[-1].object.id
                await self.manager._tasks[job]
                data=await self.manager.get_job('alice',job,self.sid)
                self.assertEqual('SUCCESS',data['status'],data['error'])


if __name__=='__main__':
    os.environ['TEST_DATABASE_URL']=asyncio.run(allocate())[0]
    unittest.main()
