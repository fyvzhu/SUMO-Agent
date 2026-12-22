import asyncio,unittest
import httpx
from fastapi import FastAPI
from helpers import JobCase,ROOT
from backend.skill_runtime.runtime import SkillRuntime
from backend.api.dependencies import get_job_manager
from backend.api.router.traffic_router import router
from backend.uploads.store import UploadStore

class TrafficJobTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp();self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        self.manager.upload_store=UploadStore(self.root/'inputs')
        app=FastAPI();app.include_router(router);app.dependency_overrides[get_job_manager]=lambda:self.manager
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test');self.addAsyncCleanup(self.client.aclose)
    async def source(self):
        job=await self.manager.submit_network('alice',{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1},'source',session_id='session-a')
        await self.manager._tasks[job['id']];return job['network_id']

    async def test_od_http_quantity_selection_and_metadata(self):
        source=await self.source()
        identity={'user_id':'alice','session_id':'session-a'}
        data=dict(method='od_pair',origin='bottom0A0',destination='C2top2',network_id=source,end=180)
        for extra in ({},dict(traffic_level='medium'),dict(vehicle_count=5,rate_vph=100)):
            bad=await self.client.post('/api/traffic',params=identity,json={**data,**extra,'request_id':'invalid'})
            self.assertEqual(422,bad.status_code,bad.text)
        for field,value,count in [('vehicle_count',4,4),('rate_vph',60,3)]:
            good=await self.client.post('/api/traffic',params=identity,json={**data,field:value,'request_id':field})
            self.assertEqual(200,good.status_code,good.text)
            await self.manager._tasks[good.json()['id']]
            records=(await self.client.get('/api/traffic',params=identity)).json()['traffic']
            record=next(r for r in records if r['job_id']==good.json()['id'])
            self.assertEqual(count,record['metadata']['vehicle_count'])
            self.assertEqual(value,record['parameters'][field])
            self.assertEqual(data['origin'],record['parameters']['origin'])
            self.assertNotIn('target_level',record['metadata'])
            self.assertNotIn('traffic_level',record['parameters'])

    async def test_actual_http_resource_keeps_the_measured_load_report(self):
        source=await self.source()
        identity={'user_id':'alice','session_id':'session-a'}
        reply=await self.client.post('/api/traffic',params=identity,json={
            'method':'random','network_id':source,'traffic_level':'light','end':60,'request_id':'measured-api'})
        self.assertEqual(200,reply.status_code,reply.text)
        await self.manager._tasks[reply.json()['id']]
        resources=(await self.client.get('/api/traffic',params=identity)).json()['traffic']
        self.assertEqual(1,len(resources))
        metadata=resources[0]['metadata']
        self.assertEqual('light',metadata['target_level'])
        self.assertIsInstance(metadata['target_met'],bool)
        self.assertIn('inserted',metadata['load_metrics'])
        self.assertIn('mean_queue_m',metadata['load_metrics'])
        self.assertTrue(metadata['traffic_validation']['simulation_executed'])
    async def test_native_queue_resource_filter_idempotence_and_source_ownership(self):
        source=await self.source();parameters={'method':'random','network_id':source,'vehicle_count':12,'end':60,'request_id':'traffic-once'}
        identity={'user_id':'alice','session_id':'session-a'}
        first=await self.client.post('/api/traffic',params=identity,json=parameters);self.assertEqual(200,first.status_code,first.text)
        again=await self.client.post('/api/traffic',params=identity,json=parameters);self.assertEqual(first.json()['id'],again.json()['id'])
        await self.manager._tasks[first.json()['id']]
        job=await self.manager.get_job('alice',first.json()['id']);self.assertEqual('SUCCESS',job['status'],job.get('error'))
        self.assertEqual(1,len(await self.manager.list_networks('alice',session_id='session-a')))
        resources=await self.manager.list_traffic('alice','session-a');self.assertEqual(1,len(resources));self.assertEqual('demand',resources[0]['type'])
        meta=resources[0]['metadata']
        self.assertEqual(12,meta['traffic_validation']['expected_vehicles'])
        self.assertEqual(meta['load_metrics']['planned'],meta['vehicle_count'])
        self.assertTrue(await self.manager.artifact('alice',resources[0]['id'],'routes'))
        self.assertFalse(await self.manager.list_traffic('alice','session-b'))
        bad=await self.client.post('/api/traffic',params={'user_id':'bob','session_id':'session-a'},json=parameters);self.assertEqual(422,bad.status_code)
        bad=await self.client.post('/api/traffic',params=identity,json={**parameters,'request_id':'bad','source_sha256':'0'*64});self.assertEqual(409,bad.status_code)
        self.assertFalse(await self.manager.artifact('bob',resources[0]['id'],'routes'))
        zero=await self.manager.submit_traffic('alice',{'method':'random','network_id':source,'traffic_level':'light','end':1},'zero',session_id='session-a')
        await self.manager._tasks[zero['id']]
        finished=await self.manager.get_job('alice',zero['id']);self.assertEqual('SUCCESS',finished['status'],finished.get('error'))
        self.assertEqual('completed_empty_demand',finished['progress'])
        empty=await self.manager.get_network('alice',zero['network_id']);self.assertEqual(0,empty['metadata']['vehicle_count'])

    async def test_input_http_session_and_hash_boundaries(self):
        store=self.manager.upload_store
        item=store.create_input('alice','session-a','t','counts',b'edge_id,begin,end,count\ne,0,60,3\n','counts.csv')
        result=await self.client.get('/api/traffic-inputs',params={'user_id':'alice','session_id':'session-a'})
        self.assertEqual(1,len(result.json()['inputs']))
        result=await self.client.get(f"/api/traffic-inputs/{item['id']}/file",params={'user_id':'alice','session_id':'session-b'})
        self.assertEqual(404,result.status_code)
