"""Actual multipart API and persisted dialogue integration without external services."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from types import SimpleNamespace
from agent_model import Model, select, REAL, reply
from backend.domain.state import DialogueState
from backend.agent.dialogue import DialogueEngine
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
        self.manager = SimpleNamespace()
        self.manager.upload_store = UploadStore(Path(self.temp.name))
        self.model = Model()
        self.model.queue.extend([*select(REAL,'polygon'), ('set_output',dict(mode='default')),
                                 ('validate_task',{}),reply('请提供边界')])
        self.engine = DialogueEngine(job_manager=self.manager,llm=self.model)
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
        response = await self.client.post('/api/chat',json={'user_id':'u1','message_id':'start','text':'上传多边形生成真实路网，使用默认目录'})
        self.assertEqual(200,response.status_code,response.text)
        self.sid = response.json()['session_id']
        self.assertNotIn('upload', response.json()['messages'][0])

    async def upload(self, data=POLYGON, owner='u1', name='area.geojson'):
        return await self.client.post('/api/uploads', data={'user_id':owner,'session_id':self.sid},
                                      files={'file':(name,data)})

    async def send(self, *rows, text='', mid='upload'):
        return await self.client.post('/api/chat', json=dict(user_id='u1',session_id=self.sid,
            message_id=mid, text=text, attachments=[dict(type='file',resource_id=r['resource_id']) for r in rows]))

    async def test_invalid_then_replacement_then_replay(self):
        task = self.repo.states['u1'].active_task
        error = await self.upload(b'bad csv')
        self.assertGreaterEqual(error.status_code,400)
        self.assertNotIn('upload_id',self.repo.states['u1'].active_task.slots)
        response = await self.upload()
        self.assertEqual(200,response.status_code,response.text)
        row = response.json()
        self.assertEqual(len(self.repo.states['u1'].current_session().turns),1)
        self.assertFalse(self.repo.states['u1'].current_session().attachments)
        self.model.queue.extend([('inspect_file',{'resource_id':row['resource_id']}),
                                 ('bind_resource',{'role':'auto'}),('validate_task',{}),
                                 reply('已核验，确认使用该多边形和默认目录？','request_confirmation')])
        result = await self.send(row)
        self.assertEqual(200,result.status_code,result.text)
        current = self.repo.states['u1'].active_task
        self.assertEqual(task.task_id,current.task_id)
        self.assertTrue(current.slots['upload_id'])
        self.assertEqual('waiting_approval',current.status)
        self.assertEqual(result.json(),(await self.send(row)).json())
        self.assertGreaterEqual((await self.send(row,text='different')).status_code,400)
        self.assertGreaterEqual((await self.upload(owner='someone_else')).status_code,400)
        replacement = (await self.upload()).json()
        self.assertNotEqual(row['resource_id'],replacement['resource_id'])
        self.model.queue.extend([('bind_resource',{'role':'polygon'}),('validate_task',{}),
                                 reply('请重新确认','request_confirmation')])
        await self.send(replacement, text='确认', mid='replace')
        self.assertNotIn('submit_task',self.model.calls[-4][0])
        self.assertEqual('waiting_approval',self.repo.states['u1'].active_task.status)

    async def test_attachments_before_task_and_later_binding(self):
        state = self.repo.states['u1']
        state.end_active_task()
        row = (await self.upload()).json()
        other = (await self.upload(b'O_lon,O_lat,D_lon,D_lat\n113,23,114,24\n',name='trips.csv')).json()
        self.model.queue.extend([('list_files',{}),('inspect_file',dict(resource_id=other['resource_id'])),
                                 reply('需要怎样使用这两份数据？')])
        result = await self.send(row,other)
        self.assertEqual(200,result.status_code,result.text)
        self.assertIsNone(self.repo.states['u1'].active_task)
        profile = json.loads(self.model.calls[-1][1][-1].content)['profile']
        self.assertEqual(profile['rows'],1)
        self.assertTrue({'od_data','od_extent'} <= set(profile['candidate_roles']))
        self.assertNotIn('113',str(profile))
        self.assertEqual(2,len(self.repo.states['u1'].current_session().attachments))
        self.model.queue.extend([*select(REAL,'polygon'),
                                 ('bind_resource',dict(resource_id=row['resource_id'],role='polygon')),
                                 ('validate_task',{}),reply('请选保存目录')])
        await self.send(text='用多边形下载路网',mid='later')
        self.assertTrue(self.repo.states['u1'].active_task.slots['upload_id'])

    async def test_version_integrity_and_owner_scope(self):
        from backend.uploads.workspace import load, folder
        row = (await self.upload()).json()
        store = self.manager.upload_store
        key = row['resource_id']
        for owner, sid in [('u2',self.sid),('u1','other')]:
            with self.assertRaises(ValueError):
                load(store, owner, sid, key)
        original = folder(store,'u1',self.sid) / key / 'original'
        original.write_bytes(b'x' * len(POLYGON))
        with self.assertRaises(ValueError):
            load(store,'u1',self.sid,key,with_bytes=True)

    async def test_old_multipart_contract_is_not_a_second_chat_endpoint(self):
        r = await self.client.post('/api/uploads', data={'user_id':'u1','session_id':self.sid,
                                   'task_id':'stale','message_id':'legacy'},files={'file':('x.json',POLYGON)})
        self.assertEqual(422,r.status_code)
        self.assertEqual(len(self.repo.states['u1'].current_session().turns),1)

    async def test_staging_does_not_extend_idle_deadline(self):
        session = self.repo.states['u1'].current_session()
        session.last_activity_at -= 300
        before = session.last_activity_at
        response = await self.upload()
        self.assertEqual(200,response.status_code)
        self.assertEqual(before,self.repo.states['u1'].current_session().last_activity_at)
