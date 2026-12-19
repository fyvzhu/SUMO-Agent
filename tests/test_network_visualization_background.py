"""Reuse native editing/OSM fixtures for preview geometry and optional polygons."""
import unittest,json,tempfile,xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch,AsyncMock
import test_network_edit as fixtures
from helpers import ROOT
from backend.skill_runtime.runtime import SkillRuntime
from backend.infrastructure.sumo import real_network as rn


def scene_osm():
    root=ET.parse(ROOT/'tests/fixtures/roads.osm.xml').getroot()
    for index,(lon,lat) in enumerate([(116.4001,39.9001),(116.4003,39.9001),(116.4003,39.9003),(116.4001,39.9003)]):
        ET.SubElement(root,'node',id=str(900+index),lon=str(lon),lat=str(lat))
    building=ET.SubElement(root,'way',id='999')
    for i in (900,901,902,903,900):ET.SubElement(building,'nd',ref=str(i))
    ET.SubElement(building,'tag',k='building',v='yes')
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)


class VisualizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):await fixtures.NetworkEditTests.asyncSetUp(self)
    async def test_registered_view_retains_exact_target_and_source_version(self):
        result=await SkillRuntime(ROOT/'backend/sumo_skills').invoke('network-visualization-skill',
            {'source_file':str(self.source),'operation':'edges','edge_ids':['east']})
        view=result.metadata['result']
        self.assertEqual(['east'],view['selected_edges'])
        self.assertEqual(self.original,self.source.read_bytes())
        self.assertTrue(view['edges']);self.assertEqual(64,len(view['source_sha256']))
        self.assertTrue(next(e for e in view['edges'] if e['id']=='east')['shape'])
        with self.assertRaises(ValueError):
            await SkillRuntime(ROOT/'backend/sumo_skills').invoke('network-visualization-skill',
                {'source_file':str(self.source),'operation':'edges','edge_ids':['missing']})

    async def test_named_view_resolves_exact_roads_and_never_falls_back_to_whole_network(self):
        runtime=SkillRuntime(ROOT/'backend/sumo_skills')
        parameters={'source_file':str(self.source),'operation':'visualize','road_name':'人民路-east'}
        view=(await runtime.invoke('network-query-skill',parameters)).metadata['result']
        self.assertEqual(['east','east_reverse'],view['selected_edges'])
        with self.assertRaises(ValueError):
            await runtime.invoke('network-query-skill',{**parameters,'road_name':'不存在的道路'})

    async def test_actual_attribute_and_deleted_geometry_diff(self):
        runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        for op,fields in [('set_speed',{'edge_ids':['east'],'speed_kmh':23}),('delete_edges',{'edge_ids':['east']})]:
            with self.subTest(op=op):
                edited=await runtime.invoke('network-edit-skill',{'source_file':str(self.source),'source_sha256':self.sha,
                    'operation':op,**fields},self.directory/op)
                view=(await runtime.invoke('network-visualization-skill',{'source_file':str(edited.artifacts['network']),
                    'other_file':str(self.source),'operation':'diff'})).metadata['result']
                self.assertTrue(view['overlay_compatible'])
                if op=='set_speed':
                    self.assertAlmostEqual(23,view['changes']['changed_edges']['east']['after']['speed_kmh'],delta=.03)
                else:
                    self.assertIn('east',view['changes']['deleted_edges'])
                    self.assertTrue(next(e for e in view['before']['edges'] if e['id']=='east')['shape'])
                self.assertEqual(self.original,self.source.read_bytes())

    async def test_bbox_crop_preview_matches_native_complete_edge_predicate(self):
        from backend.infrastructure.sumo.network_visualization import build_view
        from backend.infrastructure.sumo.network_edit import _intersects_rectangle
        from backend.infrastructure.sumo.network_query import NetworkCatalog, _shape
        from backend.skill_runtime.visualization_models import VisualizationParameters
        catalog=NetworkCatalog(self.source)
        box=[0,0,55,55]
        expected=sorted(eid for eid,edge in catalog.edges.items()
            if _intersects_rectangle(_shape(edge.find('lane').get('shape','')),box))
        self.assertTrue(expected)
        view=build_view(VisualizationParameters(source_file=str(self.source),target_bbox=box))
        self.assertEqual(expected,view['selected_edges'])

    async def test_lane_junction_connection_targets_and_version_mismatch(self):
        runtime=SkillRuntime(ROOT/'backend/sumo_skills')
        for op,fields in [('junctions',{'junction_ids':['n1']}),('connections',{'edge_ids':['east']}),('edges',{'lane_ids':['east_0']})]:
            view=(await runtime.invoke('network-visualization-skill',{'source_file':str(self.source),'operation':op,**fields})).metadata['result']
            self.assertTrue(view['connections'])
            if op=='edges':self.assertEqual(['east'],view['selected_edges'])
        with self.assertRaises(ValueError):
            await runtime.invoke('network-visualization-skill',{'source_file':str(self.source),'expected_source_sha256':'0'*64})


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_generation_produces_projected_polygons_and_validates_sumo_loading(self):
        with tempfile.TemporaryDirectory() as directory,patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
            result=await SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60).invoke(
                'real-network-generation-skill',{'area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]},Path(directory)/'run')
            self.assertTrue(result.metadata['validated'])
            self.assertEqual('ready',result.metadata['background']['status'])
            self.assertGreater(result.metadata['background']['shape_count'],0)
            self.assertTrue(ET.parse(result.artifacts['poly']).getroot().findall('poly'))

    async def test_tool_failure_preserves_validated_road_and_empty_polygons_are_valid(self):
        from backend.infrastructure.sumo import background
        original=background.find_binary
        def unavailable(name,*args):
            if name=='polyconvert':raise RuntimeError('polyconvert unavailable')
            return original(name,*args)
        for empty in (False,True):
            with self.subTest(empty=empty),tempfile.TemporaryDirectory() as directory:
                data=(ROOT/'tests/fixtures/roads.osm.xml').read_bytes() if empty else scene_osm()
                with patch.object(rn,'_download_osm',AsyncMock(return_value=(data,rn.OSM_MAP_ENDPOINT))),patch.object(background,'find_binary',original if empty else unavailable):
                    operation=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60).invoke('real-network-generation-skill',
                        {'area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]},Path(directory)/'run')
                    if not empty:
                        result=await operation
                        self.assertTrue(result.metadata['validated']);self.assertNotIn('poly',result.artifacts)
                        continue
                    result=await operation
                self.assertTrue(result.metadata['validated']);self.assertIn('poly',result.artifacts)
                self.assertEqual('empty',result.metadata['background']['status'])

    async def test_background_query_keeps_scene_ways_and_multipolygon_members(self):
        import httpx
        with patch.object(rn,'_map_eligible',return_value=False),patch.object(rn,'_request',AsyncMock(return_value=scene_osm())) as request:
            async with httpx.AsyncClient(timeout=45) as client:
                await rn._download_osm(client,[116.39,39.89,116.41,39.91],include_background=True)
        query=request.call_args.kwargs['data']['data']
        self.assertIn('way["building"]',query);self.assertIn('multipolygon',query);self.assertIn('>>',query)
