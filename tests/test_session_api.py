"""Real MySQL sessions, HTTP history ownership, scoped jobs and paused-flow restoration."""
import asyncio
import httpx
from fastapi import FastAPI
from uuid import uuid4
from helpers import JobCase,ROOT
from backend.api.router.chat_router import router as chat_router
from backend.api.router.network_router import router as network_router
from backend.api.dependencies import get_dialogue_service,get_job_manager
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan
from backend.repository.dialogue_state_repository import DialogueStateRepository
from backend.service.dialogue_service import DialogueService
from backend.skill_runtime.runtime import SkillRuntime


class Planner:
    async def predict(self,state,**kwargs):
        text=state.pending_turn.user_message.text
        if text=='轻车流':
            commands=[{'command':'start_flow','flow':'traffic_generation'},{'command':'set_slots','slots':{'method':'random','traffic_level':'light'}}]
        elif text=='查询摘要':
            commands=[{'command':'start_flow','flow':'network_query'},{'command':'set_slots','slots':{'query_action':'summary'}}]
        elif text=='下载测试路网':
            commands=[{'command':'start_flow','flow':'real_network_generation'},
                      {'command':'set_slots','slots':{'bbox':[116.399,39.899,116.402,39.902]}}]
        elif text=='参数':
            commands=[{'command':'set_slots','slots':{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1}}]
        else:commands=[{'command':'start_flow','flow':'real_network_generation'}]
        return TurnPlan.from_dict({'task':{'commands':commands},'chitchat':None})


class SessionApiTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from backend.model.dialogue_state_record import DialogueStateRecord
        from backend.simulation.resources import owner_key
        self.created_rows.update((DialogueStateRecord,owner_key(owner)) for owner in ('alice','bob'))
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner())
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
        from backend.model.dialogue_state_record import DialogueStateRecord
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

    async def test_display_number_increments_with_new_uuid_and_output_parent(self):
        async def grid(sid, label):
            source=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1},'numbered',session_id=sid)
            await asyncio.wait_for(self.manager._tasks[source['id']],60)
            path=await self.manager.artifact('alice',source['network_id'],'network',session_id=sid)
            self.assertEqual([path],list(path.parent.iterdir()))
            self.assertTrue(path.parent.parent.name.startswith(label + '_'))
            # Force submission and completion to be in different seconds, even on fast machines.
            from datetime import timedelta
            from backend.model.job_record import JobRecord
            async with self.sessions() as conn:
                job_row = await conn.get(JobRecord, source['id'])
                job_row.finished_at += timedelta(seconds=2)
                await conn.commit()
            row, = await self.manager.list_networks('alice',sid)
            job = await self.manager.get_job('alice',source['id'],session_id=sid)
            self.assertEqual(row['resource_at'],job['finished_at']+'Z')
            detail = await self.manager.get_network('alice', source['network_id'], session_id=sid)
            self.assertEqual(row['resource_at'], detail['resource_at'])
            return path
        a=await self.create()
        path=await grid(a,'session_001')
        response=await self.client.delete('/api/sessions/'+a,params={'user_id':'alice'})
        self.assertEqual(200,response.status_code)
        b=response.json()['current_session_id']
        self.assertEqual('session_002',response.json()['sessions'][0]['label'])
        self.assertNotEqual(a,b)
        self.assertEqual([],await self.manager.list_networks('alice',b))
        self.assertNotEqual(path.parent.parent,(await grid(b,'session_002')).parent.parent)
        self.assertTrue(path.is_file())

    async def test_isolated_context_history_replay_output_and_automatic_resume(self):
        a=await self.create()
        source=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1},'fixture',session_id=a)
        await asyncio.wait_for(self.manager._tasks[source['id']],60)
        path=await self.manager.artifact('alice',source['network_id'],'network')
        self.assertRegex(path.parent.name if path.name.startswith('output_') else path.parent.parent.name, r'^session_\d{3}_\d{8}_\d{6}_\d{6}$')
        result=await self.say(a,'生成A')
        self.assertIn('接下来我将为您完成路网生成任务！',str(result))
        await self.say(a,'参数')
        b=await self.create();result=await self.say(b,'生成B')
        self.assertNotIn('放一放',str(result))
        state=await self.state();self.assertEqual('choose_type',state.active_task.step_id)
        self.assertNotIn('nx',state.active_task.slots)
        reply=await self.say(a,'查询摘要')
        self.assertIn('先把路网生成放一放',str(reply))
        self.assertIn('source_network',str(reply))
        reply=await self.say(a,'1')
        self.assertIn('继续刚才的路网生成',str(reply))
        state=await self.state()
        self.assertEqual('real_network_generation',state.active_task.flow_id)
        self.assertEqual(3,state.active_task.slots['nx']);self.assertFalse(state.paused_tasks)
        self.assertFalse(state.active_task.slots.get('user_confirmation'))
        self.assertEqual(1,len(await self.manager.list_jobs('alice',session_id=a)))
        self.assertEqual([],await self.manager.list_networks('alice',session_id=b))
        hist=await self.client.get('/api/chat/history',params={'user_id':'alice','session_id':b})
        self.assertIn('生成B',hist.text);self.assertNotIn('生成A',hist.text)
        mid=uuid4().hex;first=await self.say(a,'确认',mid);again=await self.say(a,'确认',mid)
        self.assertEqual(first,again)
        job=next(m['object'] for m in first['messages'] if m.get('object'))
        await asyncio.wait_for(self.manager._tasks[job['id']],60)
        self.assertEqual(2,len(await self.manager.list_jobs('alice',session_id=a)))
        self.assertEqual([],await self.manager.list_jobs('alice',session_id=b))
        await self.say(b,'参数',mid)
        self.assertEqual('confirm',(await self.state()).active_task.step_id)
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

    async def test_import_net_and_query_then_reuse_for_edit_and_traffic(self):
        sid=await self.create()
        other=await self.create()
        source=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1},'fixture',session_id=other)
        await asyncio.wait_for(self.manager._tasks[source['id']],60)
        path=await self.manager.artifact('alice',source['network_id'],'network')
        response=await self.say(sid,'查询摘要')
        token=response['messages'][-1]['upload']['task_id']
        form=dict(user_id='alice',session_id=sid,message_id='upload-test',task_id=token)
        async def send(data):
            return await self.client.post('/api/uploads',data=form,files={'file':('imported.net.xml',data)})
        self.assertEqual(422,(await send(b'<routes/>')).status_code)
        self.assertEqual(422,(await send(b'<!DOCTYPE net><net/>')).status_code)
        result=await send(path.read_bytes())
        self.assertEqual(200,result.status_code,result.text)
        self.assertIn('路网概况', result.text)
        self.assertEqual(result.json(),(await send(path.read_bytes())).json())
        records=await self.manager.list_networks('alice',sid)
        self.assertEqual(1,len(records))
        net=records[0]['id']
        self.assertEqual('imported.net.xml',records[0]['filename'])
        for suffix in ('/artifacts/network',''):
            response=await self.client.get('/api/networks/'+net+suffix,params=dict(user_id='alice',session_id=other))
            self.assertEqual(404,response.status_code)
        catalog=await self.manager.source_catalog('alice',net)
        for job in [await self.manager.submit_edit('alice',net,dict(operation='set_speed',source_sha256=catalog.source_sha256,edge_ids=[next(iter(catalog.edges))],speed_kmh=21),'edit-upload',sid),
                    await self.manager.submit_traffic('alice',dict(method='random',network_id=net,vehicle_count=10,end=100),'traffic-upload',sid)]:
            await asyncio.wait_for(self.manager._tasks[job['id']],90)
            self.assertEqual('SUCCESS',(await self.manager.get_job('alice',job['id'],sid))['status'])
        self.assertEqual(path.read_bytes(),(await self.manager.artifact('alice',net,'network')).read_bytes())

    async def test_download_retry_after_failure_restores_waiting_flow(self):
        from unittest.mock import patch
        from backend.infrastructure.sumo import real_network
        sid=await self.create()
        await self.say(sid,'轻车流')
        await self.say(sid,'下载测试路网')
        destination=self.root/'自定义'
        await self.say(sid,str(destination))
        async def resume(job):
            response=await self.client.post('/api/chat/resume-job',json=dict(user_id='alice',session_id=sid,job_id=job))
            return response.json()['resumed']
        osm=(ROOT/'tests/fixtures/roads.osm.xml').read_bytes()
        with patch.object(real_network,'_download_osm',side_effect=[RuntimeError('模拟断网'), (osm,'osm_map')]) as download:
            submit=await self.say(sid,'确认')
            job=submit['messages'][-1]['interaction']['job_id']
            await asyncio.wait_for(self.manager._tasks[job],40)
            old=await self.manager.get_job('alice',job,sid)
            self.assertEqual('FAILED',old['status'])
            self.assertIn('请重试',old['notification'])
            self.assertTrue(await resume(job))
            other=await self.create()
            await self.say(other,'请重试')
            self.assertFalse(await self.manager.list_jobs('alice',other))
            retry=await self.say(sid,'请重试','unique')
            self.assertIn('已重新提交', retry['messages'][0]['text'])
            new=retry['messages'][-1]['interaction']['job_id']
            self.assertNotEqual(job,new)
            self.assertFalse(await resume(job))
            await asyncio.wait_for(self.manager._tasks[new],40)
            result=await self.manager.get_job('alice',new,sid)
            self.assertEqual('SUCCESS',result['status'],result['error'])
            self.assertEqual(result['parameters'],old['parameters'])
            self.assertEqual(download.await_count,2)
            self.assertEqual(len(list(destination.glob('*.net.xml'))),1)
            self.assertTrue(await resume(new))
            self.assertEqual((await self.state()).active_task.slots['network_id'],result['network_id'])

    async def test_job_event_rebinds_without_user_turn_or_renewal(self):
        sid=await self.create()
        await self.say(sid,'轻车流')
        await self.say(sid,'生成路网')
        summary=await self.say(sid,'参数')
        old=summary['messages'][-1]['interaction']['id']
        self.assertEqual('confirm',summary['messages'][-1]['interaction']['kind'])
        await self.say(sid,'使用默认目录')
        response=await self.client.post('/api/chat',json=dict(user_id='alice',session_id=sid,text='确认',interaction_id=old))
        self.assertEqual(409,response.status_code)
        waiting=await self.say(sid,'确认')
        job=waiting['messages'][-1]['interaction']['job_id']
        if job in self.manager._tasks:
            await asyncio.wait_for(self.manager._tasks[job],60)
        before=(await self.state()).current_session()
        for expected in (True,False):
            response=await self.client.post('/api/chat/resume-job',json=dict(user_id='alice',session_id=sid,job_id=job))
            self.assertEqual(200,response.status_code,response.text)
            self.assertEqual(expected,response.json()['resumed'])
        after=await self.state()
        self.assertEqual(len(before.turns),len(after.current_session().turns))
        self.assertEqual(before.last_activity_at,after.current_session().last_activity_at)
        self.assertEqual('confirm',after.active_task.interaction['kind'])
        self.assertEqual((await self.manager.get_job('alice',job,sid))['network_id'],after.active_task.slots['network_id'])
        self.assertEqual(1,len(await self.manager.list_jobs('alice',sid)))
        history=await self.client.get('/api/chat/history',params=dict(user_id='alice',session_id=sid))
        self.assertIn('请确认车流生成参数',history.json()['messages'][-1]['text'])
