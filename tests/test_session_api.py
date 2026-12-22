"""Real MySQL sessions, HTTP history ownership, scoped jobs and paused-flow restoration."""
import asyncio
import httpx
from fastapi import FastAPI
from uuid import uuid4
from helpers import JobCase,ROOT
from backend.api.router.chat_router import router as chat_router
from backend.api.router.network_router import router as network_router
from backend.api.dependencies import get_dialogue_service,get_job_manager
from backend.agent.dialogue import DialogueEngine
from agent_model import Model, reply, SIMPLE, select
from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
from backend.service.dialogue_service import DialogueService
from backend.skill_runtime.runtime import SkillRuntime


class SessionApiTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from backend.persistence.models.dialogue_state_record import DialogueStateRecord
        from backend.simulation.resources import owner_key
        self.created_rows.update((DialogueStateRecord,owner_key(owner)) for owner in ('alice','bob'))
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        self.model = Model()
        self.model.queue.extend([reply('测试应答')]*8)
        engine=DialogueEngine(job_manager=self.manager,llm=self.model)
        async def service():
            async with self.sessions() as session:
                yield DialogueService(DialogueStateRepository(session),engine)
        from backend.api.router.upload_router import router as upload_router
        from backend.uploads.store import UploadStore
        self.manager.upload_store=UploadStore(self.root/'uploads')
        app=FastAPI();app.include_router(chat_router);app.include_router(network_router);app.include_router(upload_router)
        app.dependency_overrides[get_dialogue_service]=service
        app.dependency_overrides[get_job_manager]=lambda:self.manager
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
    async def create(self,owner='alice'):
        response=await self.client.post('/api/sessions',json={'user_id':owner})
        self.assertEqual(200,response.status_code,response.text);return response.json()['session_id']
    async def say(self,sid,text,mid=None,owner='alice'):
        response=await self.client.post('/api/chat',json={'user_id':owner,'session_id':sid,'message_id':mid or uuid4().hex,'text':text})
        self.assertEqual(200,response.status_code,response.text);return response.json()
    async def state(self):
        async with self.sessions() as session:return await DialogueStateRepository(session).load('alice')

    async def test_job_selection_cannot_move_a_foreign_session_resource_into_focus(self):
        a=await self.create()
        job=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,
            'road_length_m':100,'lanes':1},'job-focus',session_id=a)
        await self.manager._tasks[job['id']]
        b=await self.create()
        denied=await self.client.post('/api/chat',json={'user_id':'alice','session_id':b,
            'message_id':uuid4().hex,'object':{'type':'job','id':job['id']}})
        self.assertEqual(200,denied.status_code,denied.text)
        self.assertIsNone((await self.state()).focused_object)
        accepted=await self.client.post('/api/chat',json={'user_id':'alice','session_id':a,
            'message_id':uuid4().hex,'object':{'type':'job','id':job['id']}})
        self.assertEqual(200,accepted.status_code,accepted.text)
        self.assertEqual(job['id'],(await self.state()).focused_object.id)
    async def test_persist_counter_from_pre_upgrade_session_and_output_directories(self):
        from unittest.mock import patch
        import json
        from backend.config.config import settings
        from backend.persistence.models.dialogue_state_record import DialogueStateRecord
        from backend.simulation.resources import owner_key
        await self.create()
        async with self.sessions() as conn:
            row = await conn.get(DialogueStateRecord, owner_key('alice'))
            data = json.loads(row.state_json)
            data.pop('last_session_number')
            row.state_json = json.dumps(data)
            await conn.commit()
        store = self.manager.output_store
        store.allocate('alice', 'session_008_20261218_110000_123456')
        with patch.object(settings, 'output_root', store.root):
            sid = await self.create()
            self.assertEqual((await self.state()).current_session().label, 'session_009')
            await self.client.delete('/api/sessions/' + sid,params={'user_id':'alice'})
            await self.create()
            self.assertEqual((await self.state()).current_session().label, 'session_010')

    async def test_foreign_session_is_rejected_and_new_session_is_persisted(self):
        sid=await self.create()
        response=await self.client.post('/api/chat',json={'user_id':'bob','session_id':sid,'message_id':'x','text':'生成'})
        self.assertEqual(409,response.status_code)
        response=await self.client.get('/api/chat/history',params={'user_id':'bob','session_id':sid})
        self.assertEqual(404,response.status_code)
        response=await self.client.get('/api/sessions',params={'user_id':'alice'})
        self.assertEqual(sid,response.json()['sessions'][0]['session_id'])

    async def test_user_id_contract_and_persistent_session_deletion(self):
        mismatch=await self.client.get('/api/sessions',params={'sender_id':'alice'})
        self.assertEqual(422,mismatch.status_code)
        first=await self.client.post('/api/sessions',json={'user_id':'alice'})
        self.assertEqual(200,first.status_code,first.text);a=first.json()['session_id']
        await self.say(a,'生成A')
        b=await self.create()
        forbidden=await self.client.delete('/api/sessions/'+a,params={'user_id':'bob'})
        self.assertEqual(404,forbidden.status_code)
        deleted=await self.client.delete('/api/sessions/'+a,params={'user_id':'alice'})
        self.assertEqual(200,deleted.status_code,deleted.text)
        self.assertEqual(b,deleted.json()['current_session_id'])
        history=await self.client.get('/api/chat/history',params={'user_id':'alice','session_id':a})
        self.assertEqual(404,history.status_code)
        deleted=await self.client.delete('/api/sessions/'+b,params={'user_id':'alice'})
        self.assertEqual(200,deleted.status_code,deleted.text)
        replacement=deleted.json()['current_session_id']
        self.assertNotIn(replacement,(a,b))
        reply=await self.client.post('/api/chat',json={'user_id':'alice','session_id':replacement,'text':'生成路网'})
        self.assertEqual(200,reply.status_code,reply.text)
        self.assertEqual('alice',reply.json()['user_id'])
        self.assertEqual(replacement,reply.json()['session_id'])
        self.assertNotIn('sender_id',reply.json())
        self.assertNotIn('放一放',str(reply.json()))
        state=await self.state();self.assertEqual([replacement],[s.session_id for s in state.sessions])

    async def test_deletion_preserves_outputs_without_inheriting_them(self):
        a=await self.create()
        job=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,
            'road_length_m':100,'lanes':1},'delete-artifact',session_id=a)
        await asyncio.wait_for(self.manager._tasks[job['id']],60)
        path=await self.manager.artifact('alice',job['network_id'],'network')
        response=await self.client.delete('/api/sessions/'+a,params={'user_id':'alice'})
        self.assertEqual(200,response.status_code,response.text)
        self.assertTrue(path.is_file())
        self.assertEqual([],await self.manager.list_networks('alice',session_id=response.json()['current_session_id']))
        self.assertIsNotNone(await self.manager.get_job('alice',job['id']))

    async def test_idle_old_session_still_accepts_messages_before_six_months(self):
        import time
        old = await self.create()
        await self.say(old,'生成')
        newer = await self.create()
        state = await self.state()
        session = next(s for s in state.sessions if s.session_id == old)
        activity = time.time()-120*86400
        session.last_activity_at = activity
        async with self.sessions() as db:
            await DialogueStateRepository(db).save(state)
        history = await self.client.get('/api/chat/history',params=dict(user_id='alice',session_id=old))
        self.assertEqual(200,history.status_code)
        stored = next(s for s in (await self.state()).sessions if s.session_id == old)
        self.assertAlmostEqual(activity,stored.last_activity_at,places=3)
        self.assertEqual(old,(await self.say(old,'你是谁？'))['session_id'])
        updated = await self.state()
        self.assertEqual({old,newer},{s.session_id for s in updated.sessions})
        self.assertGreater(updated.current_session().last_activity_at,activity)
        self.assertIsNone(updated.current_session().closed_at)

    async def test_expired_explicit_request_replay_uses_the_same_replacement_session(self):
        import time
        self.model.queue.clear()
        self.model.queue.extend([*select(SIMPLE),('validate_task',{}),reply('规格？'),
                                 reply('选择路网类型')])
        a=await self.create();await self.say(a,'生成')
        state=await self.state();state.current_session().last_activity_at=time.time()-185*86400
        async with self.sessions() as session:await DialogueStateRepository(session).save(state)
        mid=uuid4().hex
        history = await self.client.get('/api/chat/history',params=dict(user_id='alice',session_id=a))
        requests = [msg['interaction'] for msg in history.json()['messages'] if msg.get('interaction')]
        self.assertTrue(requests)
        self.assertFalse(any(item['active'] for item in requests))
        first=await self.say(a,'生成',mid)
        b=first['session_id'];self.assertNotEqual(a,b)
        again=await self.say(a,'生成',mid);self.assertEqual(first,again)
        state=await self.state();self.assertEqual(2,len(state.sessions))
        self.assertEqual({},state.sessions[0].context)
        self.assertEqual(b,state.current_session_id)
