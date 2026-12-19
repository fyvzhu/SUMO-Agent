"""Actual multipart API and persisted dialogue integration without external services."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from structured_fakes import StructuredFakeListChatModel
from test_network_flow_v2 import Manager, plan
from backend.domain.state import DialogueState
from backend.domain.messages import UserMessage, MessageType
from backend.engine.builder import build_dialogue_engine
from backend.service.dialogue_service import DialogueService
from backend.api.dependencies import get_dialogue_service
from backend.api.router.chat_router import router as chat_router

POLYGON = json.dumps({'type':'Feature','properties':{'id':'zone1'},'geometry':{'type':'Polygon','coordinates':[[[116.39,39.90],[116.40,39.90],[116.40,39.91],[116.39,39.91],[116.39,39.90]]]}}).encode()


class MemoryRepository:
    def __init__(self): self.states = {}
    async def load(self, sender): return copy.deepcopy(self.states.get(sender,DialogueState(sender)))
    async def save(self, state): self.states[state.user_id] = copy.deepcopy(state)


class UploadDialogueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from backend.uploads import UploadStore
        from backend.api.router.upload_router import router as upload_router
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = Manager()
        self.manager.upload_store = UploadStore(Path(self.temp.name))
        self.engine = build_dialogue_engine(job_manager=self.manager,llm=StructuredFakeListChatModel(responses=[plan({'network_type':'real','area_mode':'polygon'}),plan({'area_mode':'bbox','bbox':[116.39,39.9,116.4,39.91]})]))
        self.repo = MemoryRepository()
        self.service = DialogueService(self.repo,self.engine)
        app = FastAPI()
        app.include_router(chat_router)
        app.include_router(upload_router)
        from backend.api.router.traffic_router import router as traffic_router
        from backend.api.dependencies import get_job_manager
        app.include_router(traffic_router)
        app.dependency_overrides[get_job_manager] = lambda: self.manager
        app.dependency_overrides[get_dialogue_service] = lambda:self.service
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
        response = await self.client.post('/api/chat',json={'user_id':'u1','message_id':'start','text':'上传多边形生成真实路网'})
        self.assertEqual(200,response.status_code,response.text)
        self.control = response.json()['messages'][-1]['upload']

    async def upload(self, data=POLYGON, mid='upload', token=None, owner='u1'):
        return await self.client.post('/api/uploads',data={'user_id':owner,'message_id':mid,'task_id':token or self.control['task_id']},files={'file':('area.geojson',data,'application/geo+json')})

    async def test_reuse_region_in_same_session_and_reject_foreign_download(self):
        state = self.repo.states['u1']
        scope = dict(user_id='u1', session_id=state.current_session_id)
        self.assertEqual(200, (await self.upload()).status_code)
        listed = await self.client.get('/api/traffic-inputs', params=scope)
        region, = listed.json()['regions']
        self.assertEqual([], listed.json()['inputs'])
        url = f"/api/traffic-inputs/{region['id']}/file"
        self.assertEqual(POLYGON, (await self.client.get(url, params=dict(scope,region=True))).content)
        denied = await self.client.get(url, params=dict(scope, region=True, session_id='other'))
        self.assertEqual(404, denied.status_code)
        await self.client.post('/api/chat',json=dict(scope,message_id='replace',text='更换文件'))
        reply = await self.client.post('/api/chat',json=dict(scope,message_id='reuse',
            object={'type':'region_input','id':region['id']}))
        self.assertIn('请确认路网生成参数',reply.text)
        self.assertEqual(region['id'], self.repo.states['u1'].active_task.payload['upload_id'])

    async def test_multipart_parses_then_confirms_and_replay_is_identical(self):
        first = await self.upload()
        self.assertEqual(200,first.status_code,first.text)
        self.assertIn('请确认',first.text)
        self.assertEqual([],self.manager.calls)
        replay = await self.upload()
        self.assertEqual(first.json(),replay.json())
        response = await self.client.post('/api/chat',json={'user_id':'u1','message_id':'yes','text':'确认'})
        self.assertEqual(200,response.status_code,response.text)
        self.assertEqual(1,len(self.manager.calls))
        self.assertEqual('polygon',self.manager.calls[0]['parameters']['area_mode'])
        self.assertEqual([116.39,39.9,116.4,39.91],self.manager.calls[0]['parameters']['bbox'])
        conflict = await self.upload(data=b'changed')
        self.assertEqual(409,conflict.status_code)

    async def test_user_id_multipart_and_expired_upload_never_stores_the_file(self):
        import time
        state=self.repo.states['u1'];old=state.current_session_id
        state.current_session().last_activity_at=time.time()-185*86400
        async def send():
            return await self.client.post('/api/uploads',data={'user_id':'u1','session_id':old,
                'message_id':'expired','task_id':self.control['task_id']},files={'file':('area.geojson',POLYGON,'application/geo+json')})
        first=await send();self.assertEqual(200,first.status_code,first.text)
        self.assertEqual('u1',first.json()['user_id'])
        self.assertNotEqual(old,first.json()['session_id'])
        self.assertIn('6个月',first.text);self.assertIn('本次未接收文件',first.text)
        self.assertIsNone(self.repo.states['u1'].active_task)
        self.assertFalse(list(Path(self.temp.name).rglob('*.geojson')))
        replay=await send();self.assertEqual(first.json(),replay.json())
        self.assertEqual(2,len(self.repo.states['u1'].sessions))

    async def test_timely_upload_crossing_idle_boundary_keeps_its_original_task(self):
        from unittest.mock import patch
        state=self.repo.states['u1'];sid=state.current_session_id
        from datetime import datetime
        state.current_session().last_activity_at=datetime(2026,1,1).timestamp()
        clock=[datetime(2026,7,1).timestamp()-1]
        store=self.manager.upload_store;original=store.create
        def slow_create(*args,**kwargs):
            clock[0]+=2
            return original(*args,**kwargs)
        with patch('time.time',side_effect=lambda:clock[0]),patch.object(store,'create',side_effect=slow_create):
            response=await self.upload(mid='crossing-boundary')
        self.assertEqual(200,response.status_code,response.text)
        self.assertIn('请确认',response.text)
        self.assertEqual(sid,response.json()['session_id'])
        self.assertEqual(sid,self.repo.states['u1'].current_session_id)
        self.assertEqual('confirm',self.repo.states['u1'].active_task.step_id)

    async def test_stale_button_rejected_after_mode_change(self):
        response = await self.client.post('/api/chat',json={'user_id':'u1','message_id':'edit','text':'改为bbox'})
        self.assertEqual(200,response.status_code)
        rejected = await self.upload()
        self.assertEqual(409,rejected.status_code,rejected.text)
        self.assertNotIn('upload_id',self.repo.states['u1'].active_task.slots)

    async def test_replace_accepted_file_revokes_old_summary_and_button(self):
        accepted = await self.upload()
        self.assertEqual(200,accepted.status_code)
        changed = await self.client.post('/api/chat',json={'user_id':'u1','message_id':'replace','text':'更换文件'})
        self.assertEqual(200,changed.status_code,changed.text)
        current = changed.json()['messages'][-1]['upload']
        self.assertIsNotNone(current)
        self.assertNotEqual(self.control['task_id'],current['task_id'])
        self.assertIsNone(self.repo.states['u1'].active_task.summary_fingerprint)
        stale = await self.upload(mid='old-replacement')
        self.assertEqual(409,stale.status_code)
        self.control = current
        replaced = await self.upload(mid='new-replacement')
        self.assertEqual(200,replaced.status_code,replaced.text)
        self.assertEqual([],self.manager.calls)

    async def test_invalid_upload_keeps_collect_state_and_history_controls(self):
        invalid = await self.upload(data=b'not json')
        self.assertEqual(422,invalid.status_code,invalid.text)
        self.assertEqual('collect_polygon_upload',self.repo.states['u1'].active_task.step_id)
        history = await self.client.get('/api/chat/history',params={'user_id':'u1'})
        self.assertEqual(self.control,history.json()['messages'][-1]['upload'])
        replacement = await self.upload(mid='replacement')
        self.assertEqual(200,replacement.status_code,replacement.text)

    async def test_empty_changed_replay_conflicts_before_parsing(self):
        accepted = await self.upload()
        self.assertEqual(200, accepted.status_code, accepted.text)
        changed = await self.upload(data=b'')
        self.assertEqual(409, changed.status_code, changed.text)

    async def test_upload_requires_mode_selection_then_reuses_normal_intake(self):
        self.service.dialogue_engine=build_dialogue_engine(job_manager=self.manager,llm=StructuredFakeListChatModel(responses=[plan({'network_type':'real'}),plan({'area_mode':'polygon'})]))
        owner='choose-first'
        menu=await self.client.post('/api/chat',json={'user_id':owner,'message_id':'menu','text':'生成真实路网'})
        self.assertEqual(200,menu.status_code)
        self.assertTrue(all(not m.get('upload') for m in menu.json()['messages']))
        rejected=await self.upload(owner=owner)
        self.assertEqual(409,rejected.status_code)
        chosen=await self.client.post('/api/chat',json={'user_id':owner,'message_id':'choose','text':'多边形范围'})
        self.assertEqual(200,chosen.status_code,chosen.text)
        self.control=chosen.json()['messages'][-1]['upload']
        self.assertEqual('上传相关文件',self.control['label'])
        accepted=await self.upload(owner=owner)
        self.assertEqual(200,accepted.status_code,accepted.text)
        self.assertIn('请确认',accepted.text)
        self.assertEqual([],self.manager.calls)

    async def test_old_history_drops_menu_upload_and_updates_file_button_label(self):
        state=self.repo.states['u1']
        message=state.sessions[-1].turns[-1].bot_messages[-1]
        message.upload={'task_id':'old-menu','label':'上传区域文件','area_mode':None,'accept':'.csv,.geojson'}
        history=await self.client.get('/api/chat/history',params={'user_id':'u1'})
        self.assertIsNone(history.json()['messages'][-1]['upload'])
        replay=await self.client.post('/api/chat',json={'user_id':'u1','message_id':'start','text':'上传多边形生成真实路网'})
        self.assertEqual(200,replay.status_code)
        self.assertIsNone(replay.json()['messages'][-1]['upload'])
        message.upload=dict(self.control,label='上传区域文件')
        history=await self.client.get('/api/chat/history',params={'user_id':'u1'})
        self.assertEqual('上传相关文件',history.json()['messages'][-1]['upload']['label'])

    async def test_dispatch_step_does_not_authorize_a_file_upload(self):
        from backend.task.flow.uploads import upload_control
        state=self.repo.states['u1']
        state.active_task.step_id='collect_upload'
        self.assertIsNone(upload_control(state))
        accepted=await self.upload()
        self.assertEqual(409,accepted.status_code,accepted.text)
        self.assertEqual([],self.manager.calls)




    async def test_turn_prompt_only_requests_missing_csv(self):
        from test_flow_interactions import Catalog
        from test_output_guidance import Planner
        manager=Catalog()
        manager.upload_store=self.manager.upload_store
        self.engine.job_manager=manager
        self.engine.task_handler.action_runner.registry.get('action_prepare_traffic').manager=manager
        for name, data, missing, provided in [
            ('inflows',b'source_edge,begin,end,vehicle_count\ne1,0,60,3\n','转向比例','入口流量'),
            ('turns',b'from_edge,to_edge,begin,end,probability\ne1,e2,0,60,1\n','入口流量','转向比例')]:
            self.engine.turn_planner=Planner([('traffic_generation',{'network_id':'a','method':'turn_ratio'})])
            result=await self.client.post('/api/chat',json={'user_id':name,'message_id':'start','text':'路网 a 转向比例'})
            token=result.json()['messages'][-1]['upload']['task_id']
            response=await self.client.post('/api/uploads',data=dict(user_id=name,message_id='partial',task_id=token),
                                            files={'file':(name+'.csv',data)})
            self.assertEqual(200,response.status_code,response.text)
            prompt=response.json()['messages'][-1]
            self.assertIn('请补充'+missing+'文件（CSV）',prompt['text'])
            self.assertNotIn(provided+'文件（CSV）',prompt['text'])
            self.assertFalse(prompt['upload']['multiple'])

    async def test_multi_traffic_files_any_order_and_stale_token(self):
        from test_flow_interactions import Catalog
        from test_output_guidance import Planner
        manager=Catalog()
        manager.upload_store=self.manager.upload_store
        self.engine.job_manager=manager
        self.engine.turn_planner=Planner([('traffic_generation',{'network_id':'a','method':'turn_ratio'})])
        handler=self.engine.task_handler
        handler.action_runner.registry.get('action_prepare_traffic').manager=manager
        result=await self.client.post('/api/chat',json={'user_id':'bob','message_id':'start','text':'路网 a 转向比例'})
        prompt=result.json()['messages'][-1]
        token=prompt['upload']['task_id']
        self.assertTrue(prompt['upload']['multiple'])
        for fragment in ('请提供以下两个文件','入口流量文件（CSV）','转向比例文件（CSV）',
                         'source_edge：入口道路 Edge ID','from_edge：进口道路 Edge ID','to_edge：出口道路 Edge ID',
                         'vehicle_count','rate_vph','probability：转向概率','转向概率之和为 1'):
            self.assertIn(fragment,prompt['text'])
        self.assertEqual(1,prompt['text'].count('可直接发送'))
        self.assertEqual(2,prompt['text'].count('begin：开始时间（秒）'))
        self.assertEqual(2,prompt['text'].count('end：结束时间（秒）'))
        files=[('file',('turns.csv',b'from_edge,to_edge,begin,end,probability\ne1,e2,0,60,1\n')),
               ('file',('inflows.csv',b'source_edge,begin,end,vehicle_count\ne1,0,60,3\n'))]
        form=dict(user_id='bob',message_id='both',task_id=token)
        response=await self.client.post('/api/uploads',data=form,files=files)
        self.assertEqual(200,response.status_code,response.text)
        self.assertEqual('confirm',self.repo.states['bob'].active_task.step_id)
        summary=response.json()['messages'][-1]['text']
        self.assertIn('时段：0–3600 秒\n输入：入口流量、转向比例文件\n输出目录：',summary)
        self.assertNotIn('passenger',summary)
        self.assertNotIn('按输入数据的记录和计数',summary)
        self.assertEqual({'turns','inflows'},set(self.repo.states['bob'].active_task.slots['inputs']))
        self.assertEqual(response.json(),(await self.client.post('/api/uploads',data=form,files=files)).json())
        form['message_id']='stale'
        self.assertEqual(409,(await self.client.post('/api/uploads',data=form,files=files)).status_code)
