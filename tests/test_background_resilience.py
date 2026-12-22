import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from helpers import ROOT
from test_network_visualization_background import scene_osm
from backend.infrastructure.sumo import background, real_network as rn
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.output import OutputRun
from helpers import JobCase
import httpx
import json
from sqlalchemy import select
from backend.persistence.models.network_record import NetworkRecord
from backend.persistence.models.job_record import JobRecord


class BackgroundResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_preflight_failure_cancels_and_reaps_sibling(self):
        started=asyncio.Event();cleaned=asyncio.Event()
        async def command(args):
            if args[0]=='polyconvert':
                await started.wait();raise RuntimeError('broken tool')
            started.set()
            try:await asyncio.sleep(60)
            finally:cleaned.set()
        with tempfile.TemporaryDirectory() as directory:
            type_file=Path(directory)/'types.xml';type_file.write_text('<types/>')
            with patch.object(background,'find_binary',side_effect=lambda name,*args:name),patch.object(background,'_typemap',return_value=type_file),patch.object(background,'run_process',command):
                with self.assertRaises(RuntimeError):await background.preflight()
        self.assertTrue(cleaned.is_set(),'A failed version check must reap its sibling')

    async def source(self, directory):
        with patch.object(rn, '_download_osm', AsyncMock(return_value=(scene_osm(), rn.OSM_MAP_ENDPOINT))):
            return await SkillRuntime(ROOT/'backend/sumo_skills', timeout_seconds=60).invoke(
                'real-network-generation-skill', {'area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]}, directory)

    async def test_background_failure_does_not_fail_validated_road(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(background, 'generate_background', AsyncMock(return_value=(None, {'status':'failed','detail':'tool unavailable'}))):
                result = await self.source(Path(directory)/'road')
            self.assertTrue(result.metadata['validated'])
            self.assertTrue(result.artifacts['network'].is_file())

    async def test_preflight_failure_prevents_download_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            source=await self.source(Path(directory)/'road')
            with patch.object(background,'find_binary',side_effect=FileNotFoundError('polyconvert unavailable')),patch.object(rn,'_download_osm',AsyncMock()) as request:
                result=await background.prepare_result_background(source,SkillRuntime(ROOT/'backend/sumo_skills'))
            request.assert_not_awaited()
            self.assertEqual('missing_tool_or_file',result.metadata['background']['category'])

    async def test_transient_http_retries_permanent_http_does_not(self):
        for code,expected in ((503,2),(429,2),(403,1)):
            with self.subTest(code=code):
                request=httpx.Request('POST',rn.OVERPASS_ENDPOINTS[0])
                failure=httpx.HTTPStatusError('failure',request=request,response=httpx.Response(code,request=request))
                with patch.object(rn,'OVERPASS_ENDPOINTS',(str(request.url),)),patch.object(rn,'_map_eligible',return_value=False),patch.object(rn,'_request',AsyncMock(side_effect=failure)) as calls,patch.object(rn.asyncio,'sleep',AsyncMock()):
                    async with httpx.AsyncClient() as client:
                        with self.assertRaises(RuntimeError):await rn._download_osm(client,[1,2,1.01,2.01],True,attempts=2)
                self.assertEqual(expected*2,calls.await_count)

    async def test_missing_background_input_is_an_internal_failure(self):
        from backend.skill_runtime.models import SkillResult
        with tempfile.TemporaryDirectory() as directory:
            source=await self.source(Path(directory)/'road')
            source=SkillResult({k:v for k,v in source.artifacts.items() if k!='osm'},source.metadata)
            result=await background.prepare_result_background(source,SkillRuntime(ROOT/'backend/sumo_skills'))
            self.assertTrue(result.metadata['validated']);self.assertEqual('failed',result.metadata['background']['status'])


    async def test_background_reuses_the_downloaded_scene_without_http(self):
        from backend.skill_runtime.models import SkillResult
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=await self.source(root/'road')
            source=SkillResult(source.artifacts,{**source.metadata,'download_source':'overpass'})
            (root/'layer').mkdir()
            with patch.object(rn,'_download_osm',AsyncMock(side_effect=AssertionError('second HTTP request'))) as download:
                result=await background.prepare_result_background(source,SkillRuntime(ROOT/'backend/sumo_skills'),root/'layer')
            download.assert_not_awaited()
            self.assertGreater(result.metadata['background']['shape_count'],0)
            self.assertNotIn('cache',result.metadata['background'])

    async def test_conversion_deadline_preserves_validated_road(self):
        with tempfile.TemporaryDirectory() as directory:
            source=await self.source(Path(directory)/'road')
            async def stalled(*args,**kwargs):await asyncio.sleep(5)
            with patch.object(background,'preflight',stalled):
                result=await asyncio.wait_for(background.prepare_result_background(source,
                    SkillRuntime(ROOT/'backend/sumo_skills',background_timeout_seconds=.03)),.5)
            self.assertTrue(result.metadata['validated'])
            self.assertEqual('timeout',result.metadata['background']['category'])


class BackgroundSupervisorTests(JobCase):
    async def source(self):
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
            job=await self.manager.submit_network('alice',{'network_type':'real','area_mode':'bbox',
                'bbox':[116.399,39.899,116.402,39.902]},'parent',session_id='session-a')
            await self.manager._tasks[job['id']]
        return job

    async def test_real_job_completion_includes_validated_poly(self):
        parent=await self.source()
        record=await self.manager.get_network('alice',parent['network_id'],session_id='session-a')
        self.assertEqual('SUCCESS',record['status']);self.assertIn('poly',record['artifacts'])
        self.assertFalse(self.manager._background_tasks)
        manifest=json.loads((await self.manager.artifact('alice',parent['network_id'],'metadata')).read_text(encoding='utf-8'))
        self.assertEqual('ready',manifest['background']['status'])

    async def test_real_job_stays_running_until_local_background_finishes(self):
        started=asyncio.Event();release=asyncio.Event();original=background.prepare_result_background
        async def slow(*args,**kwargs):
            started.set();await release.wait();return await original(*args,**kwargs)
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))),patch.object(background,'prepare_result_background',slow):
            job=await self.manager.submit_network('alice',{'network_type':'real','area_mode':'bbox',
                'bbox':[116.399,39.899,116.402,39.902]},'wait-poly',session_id='session-a')
            try:
                await asyncio.wait_for(started.wait(),60)
                self.assertEqual('RUNNING',(await self.manager.get_job('alice',job['id']))['status'])
            finally:release.set()
            await self.manager._tasks[job['id']]
        self.assertIn('poly',(await self.manager.get_network('alice',job['network_id']))['artifacts'])

    async def test_edited_layer_publication_failure_is_atomic_and_resumes(self):
        from backend.simulation import worker
        parent=await self.source();catalog=await self.manager.source_catalog('alice',parent['network_id'])
        with patch.object(worker,'_publish_layer',side_effect=OSError('disk unavailable')):
            edited=await self.manager.submit_edit('alice',parent['network_id'],{'operation':'set_speed',
                'source_sha256':catalog.source_sha256,'edge_ids':[next(iter(catalog.edges))],'speed_kmh':27},
                'child',session_id='session-a')
            await self.manager._tasks[edited['id']]
            await asyncio.gather(*list(self.manager._background_tasks.values()),return_exceptions=True)
        record=await self.manager.get_network('alice',edited['network_id'])
        self.assertEqual('SUCCESS',record['status']);self.assertNotIn('poly',record['artifacts'])
        await self.manager.close();await self.manager.start()
        await asyncio.gather(*list(self.manager._background_tasks.values()))
        self.assertIn('poly',(await self.manager.get_network('alice',edited['network_id']))['artifacts'])
