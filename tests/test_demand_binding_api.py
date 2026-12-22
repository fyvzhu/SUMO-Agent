"""Exercise paired browser inputs, local paths and session-scoped selection with SUMO."""

from uuid import uuid4

import httpx
from fastapi import FastAPI
from agent_model import Model,select,reply
from helpers import JobCase, ROOT
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL

from backend.api.dependencies import get_dialogue_service, get_job_manager
from backend.api.router.network_router import router as network_router
from backend.api.router.chat_router import router as chat_router
from backend.api.router.traffic_router import router as traffic_router
from backend.api.router.upload_router import router as upload_router
from backend.agent.dialogue import DialogueEngine
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
from backend.service.dialogue_service import DialogueService
from backend.simulation.resources import owner_key
from backend.skill_runtime.runtime import SkillRuntime
from backend.uploads.store import UploadStore


class WorkspaceApiCase(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.created_rows.add((DialogueStateRecord, owner_key('alice')))
        self.manager.skill_runtime = SkillRuntime(ROOT / 'backend/sumo_skills', timeout_seconds=60)
        self.manager.upload_store = UploadStore(self.root / 'uploads')
        self.model = Model()
        self.dialogue = DialogueEngine(job_manager=self.manager, llm=self.model)

        async def service():
            async with self.sessions() as session:
                yield DialogueService(DialogueStateRepository(session), self.dialogue)

        app = FastAPI()
        for router in (chat_router, traffic_router, upload_router, network_router):
            app.include_router(router)
        app.dependency_overrides[get_dialogue_service] = service
        app.dependency_overrides[get_job_manager] = lambda: self.manager
        self.app = app
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
        self.sid = await self.create()

    async def create(self):
        response = await self.client.post('/api/sessions', json={'user_id':'alice'})
        return response.json()['session_id']

    async def chat(self, text=None, attachments=()):
        result = await self.client.post('/api/chat', json={
            'user_id':'alice', 'session_id':self.sid, 'message_id':uuid4().hex, 'text':text, 'attachments':attachments,
        })
        self.assertEqual(200, result.status_code, result.text)
        return result.json()['messages'][-1]

    async def state(self):
        async with self.sessions() as session:
            return await DialogueStateRepository(session).load('alice')

    async def grid(self, width):
        job = await self.manager.submit_network(
            'alice', dict(network_type='simplified', nx=width, ny=3, road_length_m=100, lanes=1),
            uuid4().hex, session_id=self.sid,
        )
        await self.manager._tasks[job['id']]
        path = await self.manager.artifact('alice', job['network_id'], 'network', session_id=self.sid)
        return job['network_id'], path


    async def demand(self, nid, n):
        job=await self.manager.submit_traffic('alice',dict(method='od_pair',network_id=nid,origin='A0A1',destination='A1A2',vehicle_count=n,end=60),uuid4().hex,session_id=self.sid)
        await self.manager._tasks[job['id']]
        self.assertEqual((await self.manager.get_job('alice',job['id'],session_id=self.sid))['status'],'SUCCESS')
        return job['network_id']


class DemandBindingApi(WorkspaceApiCase):
    async def test_jobs_and_reports_are_replay_safe(self):
        nid, path = await self.grid(3)
        self.model.queue.extend([*select(TRAFFIC_SKILL,'random'),
            ('update_task',dict(network_id=nid,vehicle_count=4,end=100)),
            ('set_output',dict(mode='default')), ('validate_task',{}),
            reply('核对车流','request_confirmation')])
        prompt = await self.chat(f'随机车流 {nid} 4辆100秒，默认目录')
        self.assertEqual('confirm',prompt['interaction']['kind'])
        self.model.queue.extend([('submit_task',{}),reply('发起生成')])
        job=(await self.chat('确认'))['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        result=await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual(result['status'],'SUCCESS')
        self.model.queue.append(reply('**车流完成**'))
        payload=dict(user_id='alice',session_id=self.sid,job_id=job)
        before = (await self.state()).current_session().last_activity_at
        for expected in (True,False):
            response=await self.client.post('/api/chat/resume-job',json=payload)
            self.assertEqual(response.json(),{'resumed':expected})
        session=(await self.state()).current_session()
        self.assertEqual(before,session.last_activity_at)
        self.assertEqual([m.text for m in session.turns[-1].notifications],['**车流完成**'])
        self.assertEqual(len(session.turns),2)
        self.assertNotIn(str(self.root),str(self.model.calls[-1][1]))

    async def test_demand_and_network_pair(self):
        nid,path=await self.grid(3)
        did=await self.demand(nid,4)
        self.model.queue.extend([*select('traffic-query-skill','vehicle_total'),
                                 ('update_task',dict(network_id=nid,demand_id=did)),
                                 ('validate_task',{}), ('run_query',{}),reply('共4辆')])
        from unittest.mock import patch
        runtime = self.manager.skill_runtime
        with patch.object(runtime, 'invoke', wraps=runtime.invoke) as invoke:
            msg=await self.chat(f'查询总量 {nid} {did}')
            self.assertEqual([c.args[0] for c in invoke.await_args_list], ['traffic-query-skill'])
        # Validate only reports readiness. The next tool actually executes the query.
        import json
        validation = json.loads(self.model.calls[-2][1][-1].content)
        self.assertEqual(validation, {'ready': True, 'operation': 'vehicle_total', 'next_action': 'run_query'})
        self.assertEqual(msg['text'],'共4辆')
        self.assertIsNone((await self.state()).active_task)

    async def test_staged_net_and_demand_in_one_message(self):
        _, path = await self.grid(3)
        refs = []
        for filename, body in [('map.net.xml',path.read_bytes()),
                ('traffic.rou.xml',b'<routes><vehicle id="v" depart="0"><route edges="A0A1 A1A2"/></vehicle></routes>')]:
            r = await self.client.post('/api/uploads',data={'user_id':'alice','session_id':self.sid},
                                       files={'file':(filename,body)})
            self.assertEqual(r.status_code,200,r.text)
            refs.append(dict(type='file',resource_id=r.json()['resource_id']))
        self.model.queue.extend([*select('traffic-query-skill','vehicle_total'),
            ('bind_resource',dict(resource_id=refs[0]['resource_id'],role='source_network')),
            ('bind_resource',dict(resource_id=refs[1]['resource_id'],role='source_demand')),
            ('run_query',{}),reply('共1辆')])
        msg = await self.chat('查询这两份文件的车流总量',refs)
        self.assertEqual(msg['text'],'共1辆')
        self.assertIsNone((await self.state()).active_task)
        history = await self.client.get('/api/chat/history',params={'user_id':'alice','session_id':self.sid})
        self.assertEqual(['map.net.xml','traffic.rou.xml'],
                         [r['name'] for r in history.json()['messages'][0]['attachments']])

    async def test_sidebar_reference_is_transmitted_with_message(self):
        nid, _ = await self.grid(3)
        self.model.queue.extend([*select('network-query-skill','summary'),
            ('bind_resource',dict(resource_id=nid,role='source_network')),
            ('run_query',{}),reply('路网概况')])
        await self.chat('查询路网', [dict(type='network',resource_id=nid)])
        self.assertIsNone((await self.state()).active_task)
        self.assertIn('48',self.model.calls[-1][1][-1].content)

    async def test_invalid_role_then_valid_binding_in_same_turn(self):
        nid, _ = await self.grid(3)
        self.model.queue.extend([*select('network-query-skill', 'summary'),
            ('bind_resource', dict(resource_id=nid, role='network')),
            ('bind_resource', dict(resource_id=nid, role='source_network')),
            ('run_query', {}), reply('查询完成')])
        result = await self.chat('用这个路网查看概况', [dict(type='network', resource_id=nid)])
        self.assertEqual(result['text'], '查询完成')
        self.assertIn('48', self.model.calls[-1][1][-1].content)
        self.assertIsNone((await self.state()).active_task)

    async def test_single_demand_can_be_bound_before_selecting_operation(self):
        nid, _ = await self.grid(3)
        did = await self.demand(nid, 12)
        self.model.queue.extend([*select('traffic-query-skill'), ('validate_task', {}), reply('查什么内容？')])
        await self.chat('查询这份车流', [dict(type='demand', resource_id=did)])
        task = (await self.state()).active_task
        self.assertEqual(task.slots['demand_id'], did)
        self.assertNotIn('traffic_query_action', task.slots)
        self.model.queue.extend([select('traffic-query-skill', 'vehicle_total')[1],
                                 ('run_query', {}), reply('12 辆')])
        await self.chat('车辆总数')
        self.assertIn('12', self.model.calls[-1][1][-1].content)
        self.assertIsNone((await self.state()).active_task)
