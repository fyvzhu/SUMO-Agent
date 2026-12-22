"""Six input modes execute real SUMO tools using bounded, offline HTTP fixtures.

HTTP transport is controlled here; Nominatim/Overpass availability is not tested.
File modes receive their already resolved bbox, not an uploaded server path.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.infrastructure.sumo import real_network as rn
from backend.skill_runtime.runtime import SkillRuntime

SKILLS = ROOT / 'backend' / 'sumo_skills'
OSM = (ROOT / 'tests' / 'fixtures' / 'roads.osm.xml').read_bytes()
BBOX = [116.399, 39.899, 116.402, 39.902]
REAL_ASYNC_CLIENT = httpx.AsyncClient


class AllAreaModesExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def execute_mode(self, parameters):
        requests = []
        def respond(request):
            requests.append(request)
            if str(request.url).split('?')[0] == rn.NOMINATIM:
                return httpx.Response(200, json=[{'lon': '116.4005', 'lat': '39.9005',
                    'display_name': 'Controlled offline district',
                    'boundingbox': ['39.899', '39.902', '116.399', '116.402']}])
            if str(request.url) in rn.OVERPASS_ENDPOINTS or request.url.path == '/api/0.6/map':
                return httpx.Response(200, content=OSM, headers={'content-type': 'application/xml'})
            raise AssertionError(f'Unexpected external request: {request.url}')
        def fixture_client(*args, **kwargs):
            return REAL_ASYNC_CLIENT(*args, **kwargs, transport=httpx.MockTransport(respond))
        with tempfile.TemporaryDirectory() as temporary, patch.object(rn.httpx, 'AsyncClient', fixture_client):
            directory = Path(temporary) / parameters['area_mode']
            result = await SkillRuntime(SKILLS).invoke('real-network-generation-skill', parameters, directory)
            manifest = json.loads(result.artifacts['metadata'].read_text(encoding='utf-8'))
            self.assertEqual('SUCCESS', manifest['status'])
            self.assertEqual(parameters['area_mode'], manifest['parameters']['area_mode'])
            self.assertEqual('pass', manifest['validation']['sumo_load']['status'])
            self.assertTrue(manifest['validation']['routeability']['strict'])
            self.assertIn(manifest['quality_status'], ('pass', 'review_required'))
            self.assertGreater(manifest['edges'], 0)
            self.assertEqual(OSM, result.artifacts['osm'].read_bytes())
            self.assertEqual({'manifest.json', result.artifacts['osm'].name, result.artifacts['network'].name,result.artifacts['poly'].name},
                             {p.name for p in directory.iterdir()})
            if parameters['area_mode'] == 'place_area':
                self.assertEqual(BBOX, manifest['bbox'])
                self.assertEqual('nominatim_boundingbox', manifest['geocoding']['extent_source'])
                self.assertEqual(1, sum(str(r.url).startswith(rn.NOMINATIM) for r in requests))
            elif parameters['area_mode'] == 'coordinate_radius':
                west, south, east, north = manifest['bbox']
                self.assertAlmostEqual(116.4005, (west + east) / 2)
                self.assertAlmostEqual(39.9005, (south + north) / 2)
            else:
                self.assertEqual(BBOX, manifest['bbox'])
                self.assertEqual(parameters.get('upload_id'), manifest['parameters']['upload_id'])
                self.assertNotIn('zone_ids', manifest['parameters'])
                self.assertTrue(all(not str(r.url).startswith(rn.NOMINATIM) for r in requests))
            self.assertTrue(any(r.method == 'POST' or r.url.path == '/api/0.6/map' for r in requests))

    async def test_bbox_executes_real_netconvert_sumo_and_router_with_offline_http(self):
        await self.execute_mode({'area_mode': 'bbox', 'bbox': BBOX})

    async def test_place_area_executes_nominatim_bbox_with_offline_http(self):
        await self.execute_mode({'area_mode': 'place_area', 'location': 'Controlled offline district'})

    async def test_coordinate_radius_executes_calculated_bbox_with_offline_http(self):
        await self.execute_mode({'area_mode': 'coordinate_radius', 'center_lon': 116.4005,
                                 'center_lat': 39.9005, 'radius_km': 0.3})

    async def test_polygon_executes_resolved_bbox_with_offline_http(self):
        await self.execute_mode({'area_mode': 'polygon', 'bbox': BBOX, 'upload_id': 'polygon-fixture'})

    async def test_od_extent_executes_resolved_bbox_with_offline_http(self):
        await self.execute_mode({'area_mode': 'od_extent', 'bbox': BBOX, 'upload_id': 'od-fixture'})

    async def test_taz_extent_executes_all_uploaded_zones_with_offline_http(self):
        from types import SimpleNamespace
        from backend.domain.task_context import TaskContext
        from backend.domain.state import DialogueState
        from backend.service.resource_service import bind
        from backend.agent.tools.network_generation import PrepareNetworkGeneration
        from backend.uploads import UploadStore

        def zone(name, x, y, right, top):
            ring = [[x, y], [right, y], [right, top], [x, top], [x, y]]
            return {'type': 'Feature', 'properties': {'zone_id': name},
                    'geometry': {'type': 'Polygon', 'coordinates': [ring]}}

        data = json.dumps({'type': 'FeatureCollection', 'features': [
            zone('west', 116.399, 39.899, 116.400, 39.900),
            zone('east', 116.401, 39.901, 116.402, 39.902),
        ]}).encode()
        with tempfile.TemporaryDirectory() as temporary:
            store = UploadStore(Path(temporary))
            manager = SimpleNamespace(upload_store=store)
            state = DialogueState('owner')
            state.start_session()
            task = TaskContext('real_network_generation',
                               slots={'network_type': 'real', 'area_mode': 'taz_extent'})
            state.start_active_task(task)
            record = store.create(state.user_id, data, 'zones.geojson', task.task_id,
                                  session_id=state.current_session_id)
            bind(state, record, 'taz_extent', 'taz_extent')
            await PrepareNetworkGeneration(manager).run(state)
            self.assertEqual('taz_extent',task.payload['area_mode'])
            self.assertEqual(BBOX, task.payload['bbox'])
            self.assertEqual(record['id'], task.payload['upload_id'])
            self.assertNotIn('zone_ids', task.payload)
            # The job worker consumes the routing field before invoking the skill.
            parameters = task.payload.copy()
            self.assertEqual('real', parameters.pop('network_type'))
            await self.execute_mode(parameters)


if __name__ == '__main__':
    unittest.main()
