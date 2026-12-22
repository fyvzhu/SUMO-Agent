"""Owned/session-scoped visual APIs, automatic backgrounds and real export loading."""
import asyncio,hashlib,io,json,zipfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
import httpx
from fastapi import FastAPI
from helpers import JobCase,ROOT
from backend.api.router.network_router import router
from backend.api.dependencies import get_job_manager
from backend.skill_runtime.runtime import SkillRuntime
from backend.infrastructure.sumo import real_network as rn
from test_network_visualization_background import scene_osm


class VisualizationApiTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp();self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        app=FastAPI();app.include_router(router);app.dependency_overrides[get_job_manager]=lambda:self.manager
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test');self.addAsyncCleanup(self.client.aclose)

    async def source(self,real=False):
        parameters={'network_type':'real','area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]} if real else {'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':2}
        with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
            job=await self.manager.submit_network('alice',parameters,'source',session_id='session-a')
            await asyncio.wait_for(self.manager._tasks[job['id']],60)
            if self.manager._background_tasks:
                await asyncio.gather(*list(self.manager._background_tasks.values()))
        self.assertEqual('SUCCESS',(await self.manager.get_job('alice',job['id']))['status'])
        return job['network_id']

    async def test_visualization_ownership_version_and_real_diff(self):
        source=await self.source()
        endpoint=f'/api/networks/{source}/visualization'
        response=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json={})
        self.assertEqual(200,response.status_code,response.text);data=response.json()
        self.assertEqual(48,len(data['edges']));self.assertNotIn(str(self.root),response.text)
        self.assertEqual(422,(await self.client.post(endpoint,params={'user_id':'alice'},json={})).status_code)
        for identity in ({'user_id':'bob','session_id':'session-a'},{'user_id':'alice','session_id':'other'}):
            r=await self.client.post(endpoint,params=identity,json={});self.assertEqual(404,r.status_code)
        r=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json={'expected_source_sha256':'0'*64});self.assertEqual(409,r.status_code)
        r=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json={'source_file':'arbitrary.net.xml'});self.assertEqual(422,r.status_code)
        edge=data['edges'][0]['id']
        job=await self.manager.submit_edit('alice',source,{'source_sha256':data['source_sha256'],'operation':'set_speed','edge_ids':[edge],'speed_kmh':27},'edit',session_id='session-a')
        await asyncio.wait_for(self.manager._tasks[job['id']],60)
        result=await self.client.post(f"/api/networks/{job['network_id']}/visualization",params={'user_id':'alice','session_id':'session-a'},json={'operation':'diff','other_network_id':source})
        self.assertEqual(200,result.status_code,result.text);self.assertIn(edge,result.json()['changes']['changed_edges'])

    async def test_preview_binds_current_task_and_changed_plan_is_rejected(self):
        from backend.domain.state import DialogueState
        from backend.domain.task_context import TaskContext
        from backend.persistence.models.dialogue_state_record import DialogueStateRecord
        from backend.simulation.resources import owner_key
        source=await self.source();catalog=await self.manager.source_catalog('alice',source)
        state=DialogueState('alice');state.new_session();state.current_session().session_id='session-a';state.current_session_id='session-a'
        edge_ids = list(catalog.edges)
        state.active_task=TaskContext('network_edit','waiting_approval',slots={'network_id':source},payload={'operation':'set_speed','source_sha256':catalog.source_sha256,'edge_ids':[edge_ids[0]],'speed_kmh':27})
        state.active_task.summary_fingerprint='a'*64;state._snapshot_session()
        async with self.sessions() as session:
            session.add(DialogueStateRecord(user_id=owner_key('alice'),state_json=json.dumps(state.to_dict())))
            await session.commit()
        request={'operation':'edit_target','task_id':state.active_task.task_id,'plan_fingerprint':'a'*64,
            'expected_source_sha256':catalog.source_sha256,'edge_ids':[edge_ids[0]]}
        endpoint=f'/api/networks/{source}/visualization'
        valid=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json=request)
        self.assertEqual(200,valid.status_code,valid.text)
        invalid=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json={**request,'plan_fingerprint':'b'*64})
        self.assertEqual(409,invalid.status_code)
        for change in ({'edge_ids':[edge_ids[1]]},{'expected_source_sha256':None},
                       {'task_id':None,'plan_fingerprint':None},{'operation':'edges'}):
            invalid=await self.client.post(endpoint,params={'user_id':'alice','session_id':'session-a'},json={**request,**change})
            self.assertEqual(409,invalid.status_code,invalid.text)

    async def test_background_inheritance_and_actual_sumo_export_bundle(self):
        import subprocess
        from backend.infrastructure.sumo.environment import find_binary
        source=await self.source(real=True)
        before=await self.manager.source_catalog('alice',source);edge=next(iter(before.edges));original=before.path.read_bytes()
        edit=await self.manager.submit_edit('alice',source,{'source_sha256':before.source_sha256,'operation':'set_speed','edge_ids':[edge],'speed_kmh':27},'edit-real',session_id='session-a')
        await asyncio.wait_for(self.manager._tasks[edit['id']],60)
        if self.manager._background_tasks:
            await asyncio.gather(*list(self.manager._background_tasks.values()))
        record=await self.manager.get_network('alice',edit['network_id'])
        self.assertIn('poly',record['artifacts']);self.assertNotIn('background',record['metadata'])
        self.assertTrue(record['metadata']['background_supported'])
        self.assertEqual(original,before.path.read_bytes())
        after=await self.manager.source_catalog('alice',edit['network_id'])
        self.assertIsNotNone(after._inverse)
        a=before._geographic(before._geometry(before.edges[edge]))[0]
        b=after._geographic(after._geometry(after.edges[edge]))[0]
        self.assertAlmostEqual(a[0],b[0],places=6);self.assertAlmostEqual(a[1],b[1],places=6)
        for style in ('simple','context'):
            r=await self.client.get(f"/api/networks/{edit['network_id']}/view-bundle",params={'user_id':'alice','style':style,'session_id':'session-a'})
            self.assertEqual(200,r.status_code,r.text if r.status_code!=200 else '')
            out=self.root/style;out.mkdir()
            with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
                self.assertEqual(style=='context',any(n.endswith('.poly.xml') for n in archive.namelist()))
                archive.extractall(out)
            loaded=await asyncio.to_thread(subprocess.run,[str(find_binary('sumo')),'-c',str(out/'view.sumocfg'),'--end','0'],capture_output=True)
            self.assertEqual(0,loaded.returncode,loaded.stderr)

    async def test_removed_manual_background_endpoint_cannot_create_a_job(self):
        source=await self.source(real=True)
        path=await self.manager.artifact('alice',source,'network');original=path.read_bytes()
        before=await self.manager.list_jobs('alice',session_id='session-a')
        response=await self.client.post(f'/api/networks/{source}/background',
            params={'user_id':'alice','session_id':'session-a'},json={'request_id':'retired'})
        self.assertEqual(404,response.status_code)
        self.assertEqual(before,await self.manager.list_jobs('alice',session_id='session-a'))
        self.assertEqual(original,path.read_bytes())
