"""Read-only catalog behavior, using hand-authored SUMO/OSM fixtures."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from backend.infrastructure.sumo.network_query import NetworkCatalog


LOCATION = '<location netOffset="-500000,0" projParameter="+proj=utm +zone=50 +datum=WGS84 +units=m +no_defs"/>'
NET = '''<net version="1.20">{location}
<junction id="A" name="人民广场" x="0" y="0" type="priority"/>
<junction id="B" x="10000" y="0" type="traffic_light"/>
<junction id="C" x="20000" y="1000" type="priority"/>
<junction id="D" x="20100" y="1000" type="priority"/>
<edge id="long" name="中山路" from="A" to="B"><param key="alt_name" value="中山大道;旧中山路"/>
<lane id="long_0" index="0" speed="10" length="10000" width="3.2" allow="passenger bus" shape="0,0 10000,0"/></edge>
<edge id="reverse" name="中山路" from="B" to="A"><lane id="reverse_0" index="0" speed="10" length="10000" shape="10000,3 0,3"/></edge>
<edge id="remote" name="中山路" from="C" to="D"><lane id="remote_0" index="0" speed="20" length="100" shape="20000,1000 20100,1000"/></edge>
<edge id="cross" name="人民路" from="C" to="B"><param key="name:zh" value="人民大道"/>
<lane id="cross_0" index="0" speed="15" length="100" shape="20000,1000 10000,0"/></edge>
<edge id="osm-linked" from="D" to="C"><lane id="osm-linked_0" index="0" speed="8" length="100" shape="20100,1002 20000,1002"><param key="origId" value="42"/></lane></edge>
<edge id="42#0" from="C" to="D"><lane id="42#0_0" index="0" speed="8" length="100" shape="20000,1004 20100,1004"/></edge>
<edge id=":B_0" function="internal"><lane id=":B_0_0" index="0" speed="5" length="2" shape="10000,0 10001,1"/></edge>
<connection from="cross" to="reverse" fromLane="0" toLane="0" via=":B_0_0" dir="r" state="M"/>
</net>'''
OSM = '''<osm version="0.6"><way id="42"><tag k="name" v="Source Road"/><tag k="name:zh" v="桂林路"/><tag k="short_name" v="桂路"/><tag k="alt_name" v="老桂路;桂林大道"/></way></osm>'''


class NetworkQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / 'source.net.xml'
        self.path.write_text(NET.format(location=LOCATION), encoding='utf-8')
        self.osm_path = self.directory / 'source.osm.xml'
        self.osm_path.write_text(OSM, encoding='utf-8')
        self.catalog = NetworkCatalog(self.path, self.osm_path)

    def test_exact_chinese_aliases_precede_partial_suggestions(self):
        result = self.catalog.search_roads(road_name='人民大道')
        self.assertEqual(result['edge_ids'], ['cross'])
        self.assertTrue(result['exact'])
        self.assertFalse(result['ambiguous'])
        self.assertEqual(self.catalog.search_roads(road_name='旧中山路')['edge_ids'], ['long'])

    def test_same_name_disconnected_roads_need_a_group_choice(self):
        result = self.catalog.search_roads(road_name='中山路', limit=1)
        self.assertEqual(result['edge_ids'], ['long', 'remote', 'reverse'])
        self.assertEqual(result['total'], 3)
        self.assertEqual(len(result['matches']), 1)
        self.assertTrue(result['ambiguous'])
        self.assertEqual({tuple(g['edge_ids']) for g in result['groups']}, {('long', 'reverse'), ('remote',)})

    def test_fuzzy_candidates_are_never_an_exact_selection(self):
        result = self.catalog.search_roads(road_name='中山')
        self.assertFalse(result['exact'])
        self.assertTrue(result['ambiguous'])
        self.assertEqual(result['edge_ids'], ['long', 'remote', 'reverse'])
        self.assertEqual(self.catalog.search_roads(road_name='不存在路')['total'], 0)

    def test_osm_aliases_require_explicit_lineage_not_numeric_edge_id(self):
        for name in ['桂林路', '桂路', '老桂路', '桂林大道', 'Source Road']:
            self.assertEqual(self.catalog.search_roads(road_name=name)['edge_ids'], ['osm-linked'])
        self.assertEqual(self.catalog.road_details(['osm-linked'])['matches'][0]['name'], '桂林路')
        evidence = self.catalog.road_details(['osm-linked'])['matches'][0]['name_sources']
        self.assertTrue(any(e['source'] == 'osm' and e['way_id'] == '42' for e in evidence))

    def test_unnamed_grid_edges_remain_queryable_by_id(self):
        result = self.catalog.search_roads(edge_ids=['42#0'])
        self.assertEqual(result['edge_ids'], ['42#0'])
        self.assertIsNone(result['matches'][0]['name'])
        self.assertTrue(result['exact'])

    def test_unknown_explicit_ids_reject_whole_request(self):
        for operation, parameters in [(self.catalog.search_roads, {'edge_ids': ['long', 'missing']}),
                                      (self.catalog.road_details, {'edge_ids': ['missing']}),
                                      (self.catalog.lane_details, {'lane_ids': ['missing']}),
                                      (self.catalog.connections, {'edge_ids': ['missing']}),
                                      (self.catalog.connections, {'junction_id': 'missing'})]:
            with self.subTest(operation=operation.__name__), self.assertRaises(ValueError):
                operation(**parameters)

    def test_radius_uses_whole_long_polyline_in_meters(self):
        # 0.00004 degrees east is about 4.5m at the equator. The midpoint is 5km away.
        result = self.catalog.search_roads(road_name='中山路', center_lon=117.00004,
                                           center_lat=0.000009, radius_m=5)
        self.assertEqual(result['edge_ids'], ['long', 'reverse'])
        self.assertFalse(result['ambiguous'])

    def test_missing_projection_rejects_geographic_filter_without_broadening(self):
        self.path.write_text(NET.format(location=''), encoding='utf-8')
        catalog = NetworkCatalog(self.path)
        self.assertFalse(catalog.summary()['capabilities']['geographic'])
        self.assertEqual(catalog.search_roads(road_name='人民路')['edge_ids'], ['cross'])
        with self.assertRaises(ValueError):
            catalog.search_roads(road_name='中山路', center_lon=117, center_lat=0, radius_m=5)

    def test_partial_invalid_or_nonfinite_radius_never_broadens(self):
        for values in [{'radius_m': 10}, {'center_lon': 117, 'center_lat': 0},
                       {'center_lon': 500, 'center_lat': 0, 'radius_m': 10},
                       {'center_lon': 117, 'center_lat': 0, 'radius_m': float('nan')},
                       {'center_lon': 117, 'center_lat': 0, 'radius_m': -1}]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.catalog.search_roads(**values)

    def test_details_expose_geometry_lane_permissions_and_original_attributes(self):
        detail = self.catalog.road_details(['long'])['matches'][0]
        self.assertEqual(detail['speed_kmh'], 36)
        self.assertEqual(detail['length_m'], 10000)
        self.assertEqual(detail['geometry_xy'], [[0.0, 0.0], [10000.0, 0.0]])
        self.assertEqual(detail['num_lanes'], 1)
        lane = self.catalog.lane_details(['long_0'])['matches'][0]
        self.assertEqual(lane['allow'], ['passenger', 'bus'])
        self.assertEqual(lane['width_m'], 3.2)
        self.assertEqual(lane['edge_id'], 'long')

    def test_junction_search_intersects_named_roads_and_supports_unicode(self):
        result = self.catalog.search_junctions(road_names=['中山路', '人民路'])
        self.assertEqual(result['junction_ids'], ['B', 'C'])
        self.assertEqual(self.catalog.search_junctions(query='B', road_names=['中山路', '人民路'])['junction_ids'], ['B'])
        self.assertEqual(self.catalog.search_junctions(query='人民广场')['junction_ids'], ['A'])
        self.assertEqual(self.catalog.search_junctions(query='B')['junction_ids'], ['B'])
        self.assertEqual(self.catalog.search_junctions(road_names=['不存在路'])['total'], 0)

    def test_connections_filter_by_junction_or_edge_and_keep_lane_fields(self):
        result = self.catalog.connections(junction_id='B')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['matches'][0]['via'], ':B_0_0')
        self.assertEqual(self.catalog.connections(edge_ids=['long'])['total'], 0)
        self.assertEqual(self.catalog.connections(edge_ids=['reverse'])['total'], 1)

    def test_dtd_rejected_in_net_and_osm_including_utf16(self):
        declaration = '<!DOCTYPE net [<!ENTITY name "boom">]><net><edge id="e" name="&name;"/></net>'
        for encoding in ['utf-8', 'utf-16']:
            self.path.write_bytes(declaration.encode(encoding))
            with self.subTest(encoding=encoding), self.assertRaises(ValueError):
                NetworkCatalog(self.path)
        self.path.write_text(NET.format(location=''), encoding='utf-8')
        self.osm_path.write_text('<!DOCTYPE osm><osm/>', encoding='utf-8')
        with self.assertRaises(ValueError):
            NetworkCatalog(self.path, self.osm_path)

    def test_summary_digest_counts_and_capabilities(self):
        result = self.catalog.summary()
        self.assertEqual(result['source_sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(result['edge_count'], 6)
        self.assertEqual(result['lane_count'], 7)
        self.assertEqual(result['junction_count'], 4)
        self.assertTrue(result['capabilities']['projected'])
        self.assertTrue(result['capabilities']['geographic'])

    def test_compare_reports_changes_and_queries_do_not_modify_sources(self):
        before = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        other = self.directory / 'other.net.xml'
        other.write_text(NET.format(location=LOCATION).replace('speed="10"', 'speed="12"', 1), encoding='utf-8')
        difference = self.catalog.compare(NetworkCatalog(other, self.osm_path))
        self.assertFalse(difference['identical'])
        self.assertEqual(difference['edges']['changed'], ['long'])
        self.assertEqual(difference['edges']['added'], [])
        self.assertTrue(self.catalog.compare(self.catalog)['identical'])
        self.catalog.search_roads()
        self.catalog.search_junctions()
        self.catalog.lane_details(['long_0'])
        self.catalog.connections()
        self.assertEqual({name: (self.directory / name).read_bytes() for name in before}, before)
        self.assertEqual(set(p.name for p in self.directory.iterdir()), set(before) | {'other.net.xml'})

    def test_pagination_validates_inputs_and_keeps_all_matched_ids(self):
        result = self.catalog.search_roads(road_name='中山路', limit=1, offset=1)
        self.assertEqual(result['matches'][0]['edge_id'], 'remote')
        self.assertEqual(len(result['edge_ids']), 3)
        for values in [{'limit': 0}, {'limit': True}, {'offset': -1}, {'offset': 0.5}]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.catalog.search_roads(**values)

    def test_verified_overlay_updates_names_without_modifying_source(self):
        original = self.path.read_bytes()
        digest = self.catalog.summary()['source_sha256']
        self.catalog.apply_name_overlay({'42#0': {'name': '和平路', 'aliases': ['和平大道'],
                                                'provenance': {'method': 'verified-topology-and-lane-shape'}}})
        self.assertEqual(self.catalog.search_roads(road_name='和平大道')['edge_ids'], ['42#0'])
        detail = self.catalog.road_details(['42#0'])['matches'][0]
        self.assertEqual(detail['name'], '和平路')
        self.assertTrue(any(e['source'] == 'verified_overlay' for e in detail['name_sources']))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.catalog.summary()['source_sha256'], digest)
        self.catalog.apply_name_overlay({'42#0': '改名路'})
        self.assertEqual(self.catalog.search_roads(road_name='和平大道')['edge_ids'], [])
        self.assertEqual(self.catalog.search_roads(road_name='改名路')['edge_ids'], ['42#0'])

    def test_overlay_rejects_invalid_request_atomically(self):
        for overlay in [{'long': '安全名', 'missing': '错误名'},
                        {'long': {'name': '安全名', 'aliases': 'invalid'}}, {'long': ''}]:
            with self.subTest(overlay=overlay), self.assertRaises(ValueError):
                self.catalog.apply_name_overlay(overlay)
            self.assertEqual(self.catalog.road_details(['long'])['matches'][0]['name'], '中山路')

    def test_query_cli_reads_source_json_and_emits_json_without_output_files(self):
        source = self.directory / 'source.json'
        parameters = self.directory / 'parameters.json'
        source.write_text(json.dumps({'net_path': str(self.path), 'osm_path': str(self.osm_path)}), encoding='utf-8')
        parameters.write_text(json.dumps({'operation': 'roads', 'road_name': '桂路'}, ensure_ascii=False), encoding='utf-8')
        before = {p.name for p in self.directory.iterdir()}
        script = Path(__file__).resolve().parents[1] / 'backend/sumo_skills/network-query-skill/scripts/query.py'
        process = subprocess.run([sys.executable, str(script), '--source', str(source), '--parameters', str(parameters)],
                                 cwd=self.directory, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(result['edge_ids'], ['osm-linked'])
        self.assertEqual({p.name for p in self.directory.iterdir()}, before)


if __name__ == '__main__':
    unittest.main()
