"""Opt-in model + MySQL + SUMO test. Run with run_isolated_mysql_suite.py live_deep_agent."""
from test_demand_binding_api import WorkspaceApiCase


class LiveAgent(WorkspaceApiCase):
    async def test_mixed_dialogue(self):
        self.dialogue.agent.llm = None
        await self.chat('我想下载规格为3x3，道路长度为300m，车道数为3的简化路网')
        state = await self.state()
        self.assertIsNotNone(state.active_task)
        for k,v in dict(nx=3,ny=3,road_length_m=300,lanes=3).items():
            self.assertEqual(state.active_task.slots.get(k),v)
        response = await self.chat('默认目录')
        self.assertEqual(response['interaction']['kind'],'confirm')
        self.assertFalse(await self.manager.list_jobs('alice',session_id=self.sid))
        response = await self.chat('确认')
        job = response['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        result = await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual(result['status'],'SUCCESS')
        path = await self.manager.artifact('alice',result['network_id'],'network',session_id=self.sid)
        r = await self.client.post('/api/uploads',data={'user_id':'alice','session_id':self.sid},
                                   files={'file':('input.net.xml',path.read_bytes())})
        self.assertEqual(r.status_code,200)
        ref = dict(type='file',resource_id=r.json()['resource_id'])
        msg = await self.chat('请查询这个附件的路网概况，告诉我有多少条道路。',[ref])
        self.assertIn('48', msg['text'])
        self.assertIsNone((await self.state()).active_task)

    async def test_file_before_intent(self):
        from test_upload_dialogue import POLYGON
        self.dialogue.agent.llm = None
        result = await self.client.post('/api/uploads',data={'user_id':'alice','session_id':self.sid},
                                        files={'file':('area.geojson',POLYGON)})
        self.assertEqual(result.status_code,200)
        ref = dict(type='file',resource_id=result.json()['resource_id'])
        msg = await self.chat(attachments=[ref])
        self.assertTrue(msg['text'])
        self.assertFalse(await self.manager.list_jobs('alice',session_id=self.sid))
        msg = await self.chat('用刚才上传的多边形范围下载真实路网，使用默认目录。')
        task = (await self.state()).active_task
        self.assertEqual(task.slots['area_mode'],'polygon')
        self.assertTrue(task.slots['upload_id'])
        self.assertEqual(msg['interaction']['kind'],'confirm')
        self.assertFalse(await self.manager.list_jobs('alice',session_id=self.sid))
