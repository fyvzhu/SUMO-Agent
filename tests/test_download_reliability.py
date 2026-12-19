"""Failure reproductions with real response shapes, without public-service load."""
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.infrastructure.sumo import real_network as rn
from backend.skill_runtime.models import RealNetworkParameters

OSM = (ROOT / 'tests/fixtures/roads.osm.xml').read_bytes()
BOX = [116.393, 39.905, 116.399, 39.910]


class DownloadReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def test_city_extents_and_large_radius_have_no_application_area_cap(self):
        box = [115.4, 39.4, 117.6, 41.1]
        self.assertEqual(box, RealNetworkParameters(area_mode='bbox', bbox=box).resolved_bbox())
        self.assertEqual(4, len(RealNetworkParameters(area_mode='coordinate_radius',
            center_lon=116.4, center_lat=39.9, radius_km=100).resolved_bbox()))

    async def test_small_map_api_succeeds_when_overpass_is_unavailable(self):
        calls = []
        def respond(request):
            calls.append(request)
            if request.url.path == '/api/0.6/map':
                return httpx.Response(200, content=OSM, headers={'content-type': 'application/xml'})
            return httpx.Response(502, content=b'bad gateway')
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                data, endpoint = await rn._download_osm(client, BOX)
        self.assertEqual(OSM, data)
        self.assertEqual('https://api.openstreetmap.org/api/0.6/map', endpoint)
        self.assertEqual('GET', calls[0].method)
        self.assertEqual('116.393,39.905,116.399,39.91', calls[0].url.params['bbox'])

    def test_real_database_error_page_is_identified_before_dtd_guard(self):
        body = b'<?xml version="1.0"?><!DOCTYPE html><html><body>runtime error: open64: 2 No such file or directory /opt/osm/db//osm3s_osm_base Unix_Socket::7</body></html>'
        with self.assertRaisesRegex(ValueError, 'HTML.*open64'):
            rn._validate_osm(body)
        with self.assertRaisesRegex(ValueError, 'DTD'):
            rn._validate_osm(b'<!DOCTYPE osm [<!ENTITY x "unsafe">]><osm/>')

    async def test_large_bbox_uses_overpass_without_osm_map_api_limit(self):
        calls = []
        def respond(request):
            calls.append(request)
            return httpx.Response(200, content=OSM)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            data, endpoint = await rn._download_osm(client, [115.4,39.4,117.6,41.1])
        self.assertEqual(OSM, data)
        self.assertIn(endpoint, rn.OVERPASS_ENDPOINTS)
        self.assertTrue(all(r.url.path != '/api/0.6/map' for r in calls))

    async def test_query_deadline_fits_http_deadline_and_429_honors_retry_after(self):
        calls = []
        def respond(request):
            if request.method=='GET':return httpx.Response(429,headers={'Retry-After':'7'})
            calls.append(request)
            return (httpx.Response(429, headers={'Retry-After': '7'}) if len(calls) <= 2
                    else httpx.Response(200, content=OSM))
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock) as sleep,patch.object(rn,'_map_eligible',return_value=False):
            async with httpx.AsyncClient(timeout=45, transport=httpx.MockTransport(respond)) as client:
                await rn._download_osm(client, BOX)
        self.assertIn(b'timeout%3A40', calls[0].content)
        self.assertEqual([7], [call.args[0] for call in sleep.await_args_list])

    async def test_missing_database_is_not_retried_three_times(self):
        calls = []
        def respond(request):
            calls.append(request)
            if str(request.url) == rn.OVERPASS_ENDPOINTS[0]:
                return httpx.Response(200, content=b'<!DOCTYPE html><html>runtime error: open64 Unix_Socket missing</html>')
            return httpx.Response(503)
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.assertRaisesRegex(RuntimeError, '\\[download\\]'):
                    await rn._download_osm(client, [115.4,39.4,117.6,41.1])
        self.assertEqual(1, sum(str(r.url) == rn.OVERPASS_ENDPOINTS[0] for r in calls))

    def test_failure_phrases_distinguish_pipeline_stages(self):
        from backend.infrastructure.sumo.errors import failure_message
        for stage, phrase in [('download', '下载失败'), ('conversion', '转换失败'), ('validation', '校验')]:
            text = failure_message(f'[{stage}] PRIVATE TRACEBACK')
            self.assertIn(phrase, text)
            self.assertNotIn('PRIVATE', text)


if __name__ == '__main__': unittest.main()
