"""Production MySQL job/ownership integration; reuse existing isolated DB harness."""
import asyncio
import hashlib
import json
import httpx
from fastapi import FastAPI
from helpers import JobCase, ROOT
from backend.api.router.network_router import router
from backend.api.dependencies import get_job_manager
from backend.skill_runtime.runtime import SkillRuntime


class OperationJobTests(JobCase):
    async def test_real_and_simplified_both_query_and_edit(self):
        from unittest.mock import patch,AsyncMock
        from backend.infrastructure.sumo import real_network as rn
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        for kind in ('real','simplified'):
            with self.subTest(network_type=kind):
                parameters=({'network_type':'real','area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]}
                    if kind=='real' else {'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':2})
                with patch.object(rn,'_download_osm',AsyncMock(return_value=((ROOT/'tests/fixtures/roads.osm.xml').read_bytes(),rn.OSM_MAP_ENDPOINT))):
                    job=await self.submit(request='source-'+kind,parameters=parameters, session_id='session-a')
                    await asyncio.wait_for(asyncio.shield(self.manager._tasks[job['id']]),60)
                record=await self.manager.get_network('alice',job['network_id'])
                self.assertIsNotNone(record)
                expected_prefix='real_network_' if kind=='real' else 'simplified_network_'
                self.assertTrue(record['filename'].startswith(expected_prefix))
                self.assertEqual(record['filename'],record['name'])
                matches=await self.manager.matching_networks('alice',record['filename'])
                self.assertEqual([record['id']],[n['id'] for n in matches])
                self.assertEqual([],await self.manager.matching_networks('bob',record['filename']))
                catalog=await self.manager.source_catalog('alice',record['id'])
                edge_id=next(iter(catalog.edges))
                before=await self.manager.query_network('alice',record['id'],{'operation':'road_details','edge_ids':[edge_id]},session_id='session-a')
                self.assertEqual(edge_id,before['matches'][0]['edge_id'])
                edited=await self.manager.submit_edit('alice',record['id'],{'operation':'set_speed',
                    'source_sha256':catalog.source_sha256,'edge_ids':[edge_id],'speed_kmh':23},'edit-'+kind, session_id='session-a')
                await asyncio.wait_for(asyncio.shield(self.manager._tasks[edited['id']]),60)
                result=await self.manager.get_job('alice',edited['id'])
                self.assertEqual('SUCCESS',result['status'],result['error'])
                after=await self.manager.query_network('alice',edited['network_id'],{'operation':'road_details','edge_ids':[edge_id]},session_id='session-a')
                self.assertAlmostEqual(23,after['matches'][0]['speed_kmh'],delta=.03)
    async def source(self):
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        job=await self.submit(parameters={'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1}, session_id='session-a')
        await asyncio.wait_for(asyncio.shield(self.manager._tasks[job['id']]),60)
        self.assertEqual('SUCCESS',(await self.manager.get_job('alice',job['id']))['status'])
        return job['network_id']
    async def test_actual_query_edit_version_and_replay(self):
        source=await self.source()
        summary=await self.manager.query_network('alice',source,{'operation':'summary'},session_id='session-a')
        self.assertEqual(48,summary['edge_count'])
        roads=await self.manager.query_network('alice',source,{'operation':'search_roads'},session_id='session-a')
        edge=roads['matches'][0]['edge_id']
        path=await self.manager.artifact('alice',source,'network')
        original=path.read_bytes()
        params={'operation':'set_speed','source_sha256':hashlib.sha256(original).hexdigest(),'edge_ids':[edge],'speed_kmh':25}
        job=await self.manager.submit_edit('alice',source,params,'edit-once', session_id='session-a')
        repeated=await self.manager.submit_edit('alice',source,params,'edit-once', session_id='session-a')
        self.assertEqual(job['id'],repeated['id'])
        await asyncio.wait_for(asyncio.shield(self.manager._tasks[job['id']]),60)
        final=await self.manager.get_job('alice',job['id'])
        self.assertEqual('SUCCESS',final['status'],final.get('error'))
        details=await self.manager.query_network('alice',job['network_id'],{'operation':'road_details','edge_ids':[edge]},session_id='session-a')
        self.assertAlmostEqual(25,details['matches'][0]['speed_kmh'],delta=.03)
        self.assertEqual(original,path.read_bytes())
        self.assertEqual(2,len(await self.manager.list_networks('alice')))
        with self.assertRaises(ValueError):
            await self.manager.query_network('bob',source,{'operation':'summary'},session_id='session-a')
        with self.assertRaises(ValueError):
            await self.manager.submit_edit('bob',source,params,'foreign', session_id='session-a')
        with self.assertRaises(ValueError):
            await self.manager.submit_edit('alice',source,{**params,'source_sha256':'0'*64},'stale', session_id='session-a')
    async def test_http_query_does_not_accept_paths_or_foreign_comparison(self):
        source=await self.source()
        app=FastAPI();app.include_router(router)
        app.dependency_overrides[get_job_manager]=lambda:self.manager
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            url=f'/api/networks/{source}/query'
            response=await client.post(url,params={'user_id':'alice','session_id':'session-a'},json={'operation':'summary'})
            self.assertEqual(200,response.status_code)
            self.assertEqual(48,response.json()['edge_count'])
            for payload in ({'source_file':str(self.root)}, {'operation':'compare','other_network_id':'missing'}):
                response=await client.post(url,params={'user_id':'alice','session_id':'session-a'},json=payload)
                self.assertEqual(422,response.status_code)
            response=await client.post(url,params={'user_id':'bob','session_id':'session-a'},json={'operation':'summary'})
            self.assertEqual(422,response.status_code)
