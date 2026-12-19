"""Opt-in dedicated-MySQL tests with actual SUMO generation and artifact API."""
import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from helpers import JobCase
from backend.skill_runtime.runtime import SkillRuntime
from backend.config.config import settings


class GeneratedNetworkJobsTests(JobCase):
    async def test_grid_custom_directory_replay_artifacts_and_existing_files(self):
        self.manager.skill_runtime = SkillRuntime(settings.skill_root,timeout_seconds=30,sumo_home=settings.sumo_home)
        chosen = self.root / 'chosen'
        chosen.mkdir()
        sentinel = chosen / 'manifest.json'
        sentinel.write_text('{"untouched":true}',encoding='utf-8')
        parameters = {'network_type':'simplified','nx':3,'ny':4,'road_length_m':200,'lanes':2,'output_dir':str(chosen)}
        first = await self.submit('grid-1',parameters=parameters, session_id='session-a')
        await asyncio.wait_for(asyncio.shield(self.manager._tasks[first['id']]),30)
        job = await self.manager.get_job('alice',first['id'])
        self.assertEqual('SUCCESS',job['status'],job.get('error'))
        self.assertEqual('{"untouched":true}',sentinel.read_text())
        replay = await self.submit('grid-1',parameters=parameters, session_id='session-a')
        self.assertEqual(first['id'],replay['id'])
        second = await self.submit('grid-2',parameters=parameters, session_id='session-a')
        await asyncio.wait_for(asyncio.shield(self.manager._tasks[second['id']]),30)
        self.assertEqual('SUCCESS',(await self.manager.get_job('alice',second['id']))['status'])
        self.assertEqual(0,len(list(chosen.glob('manifest_*.json'))))
        self.assertEqual(2,len(list(chosen.glob('simplified_network_*.net.xml'))))
        for network in (first['network_id'],second['network_id']):
            resource = await self.manager.get_network('alice',network)
            self.assertNotIn('osm',resource['artifacts'])
            self.assertEqual(resource['metadata']['quality_status'], 'pass')
            path = await self.manager.artifact('alice',network,'network')
            self.assertEqual(chosen.resolve(),path.parent)
            self.assertIsNone(await self.manager.artifact('bob',network,'network'))
            log = await self.api('GET',f'/api/networks/{network}/artifacts/log')
            self.assertEqual(200,log.status_code)
            self.assertNotIn('"job_id"',log.text)
        before = {path.name for path in chosen.iterdir()}
        await self.manager.close()
        await self.manager.start()
        self.assertEqual(before,{path.name for path in chosen.iterdir()})
