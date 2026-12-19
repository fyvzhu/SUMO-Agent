"""Regressions for real user failures: dense maps, landmarks and console output."""
import asyncio,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from helpers import ROOT
from backend.infrastructure.sumo import real_network as rn
from backend.infrastructure.logging import configure_logging,logger

class NetworkRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_landmark_gets_disclosed_road_surroundings_but_district_keeps_boundary(self):
        item={'boundingbox':['39.9071482','39.9075289','116.3905678','116.3919619'],
            'category':'historic','type':'city_gate','osm_type':'relation','osm_id':8847697}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=[item]))) as c:
            box,meta=await rn.resolve_place_area(c,'北京天安门')
            self.assertLess(box[0],116.385);self.assertGreater(box[2],116.398)
            self.assertEqual(800,meta['surroundings_m'])
            self.assertEqual([116.3905678,39.9071482,116.3919619,39.9075289],meta['feature_bbox'])
            item.update(category='boundary',type='administrative')
            district,meta=await rn.resolve_place_area(c,'某区')
            self.assertEqual(item['boundingbox'],list(map(str,[district[1],district[3],district[0],district[2]])))
            self.assertNotIn('surroundings_m',meta)

    async def test_dense_map_is_split_merged_and_reuses_one_scene_source(self):
        calls=[]
        def handler(request):
            calls.append(request)
            if request.url.host!='api.openstreetmap.org':return httpx.Response(503,text='busy')
            box=list(map(float,request.url.params['bbox'].split(',')))
            if box[2]-box[0]>.015:return httpx.Response(400,text='You requested too many nodes (limit is 50000). Either request a smaller area, or use planet.osm')
            return httpx.Response(200,text='<osm version="0.6"><node id="1" lat="0" lon="0"/><node id="2" lat="0.01" lon="0.01"/><way id="3"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/></way><way id="4"><nd ref="1"/><nd ref="2"/><nd ref="1"/><tag k="building" v="yes"/></way></osm>')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            data,source=await rn._download_osm(c,[0,0,.02,.02],include_background=True,attempts=1)
        root=rn._xml_root(data,'OSM');self.assertEqual(2,len(root.findall('way')))
        self.assertGreater(len(calls),1);self.assertTrue(all(r.url.host=='api.openstreetmap.org' for r in calls))

    async def test_failed_tile_cancels_its_sibling_and_never_returns_partial_map(self):
        from backend.infrastructure.sumo.osm_map import download_map
        started=asyncio.Event();reaped=asyncio.Event()
        async def handler(request):
            box=list(map(float,request.url.params['bbox'].split(',')))
            if box[2]-box[0]>.015:return httpx.Response(400,text='You requested too many nodes')
            if box[0]==0:
                await started.wait();return httpx.Response(503,text='upstream failed')
            started.set()
            try:await asyncio.Event().wait()
            finally:reaped.set()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with self.assertRaises(httpx.HTTPStatusError):
                await asyncio.wait_for(download_map(c,[0,0,.02,.02],rn._request,rn._xml_root,rn.OSM_MAP_ENDPOINT),1)
        self.assertTrue(reaped.is_set())

    def test_business_results_reach_stdout_and_file(self):
        with tempfile.TemporaryDirectory() as d:
            stream=io.StringIO()
            with patch('sys.stdout',stream):
                configure_logging(log_dir=d);logger.info('真实路网下载成功');logger.warning('真实路网下载失败：上游返回 HTTP 503');logger.complete();logger.remove()
            file=(Path(d)/'app.log').read_text(encoding='utf-8')
            self.assertIn('真实路网下载成功',stream.getvalue());self.assertIn('HTTP 503',file)
        configure_logging()
