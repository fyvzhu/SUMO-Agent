"""Real SUMO editing regressions; fixtures and outputs use Chinese paths/names."""
import asyncio
import hashlib
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.network_edit import edit_network
from backend.skill_runtime.edit_models import EditParameters


class NetworkEditTests(unittest.IsolatedAsyncioTestCase):
    def test_crop_uses_segment_intersection_not_only_shape_envelope(self):
        from backend.infrastructure.sumo.network_edit import _intersects_rectangle
        self.assertFalse(_intersects_rectangle([(0,100),(100,0)],[0,0,10,10]))
        self.assertTrue(_intersects_rectangle([(-10,5),(100,5)],[0,0,10,10]))
        self.assertTrue(_intersects_rectangle([(5,5),(6,6)],[0,0,10,10]))
        self.assertFalse(_intersects_rectangle([(20,0),(20,100)],[0,0,10,10]))
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='路网编辑-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.source = self.directory / '中文路网.net.xml'
        nodes = ET.Element('nodes')
        for id_, x, y in [('n0', 0, 0), ('n1', 100, 0), ('n2', 100, 100), ('n3', 0, 100)]:
            ET.SubElement(nodes, 'node', id=id_, x=str(x), y=str(y), type='traffic_light' if id_ == 'n1' else 'priority')
        edges = ET.Element('edges')
        for id_, a, b in [('east', 'n0', 'n1'), ('north', 'n1', 'n2'), ('west', 'n2', 'n3'), ('south', 'n3', 'n0')]:
            for edge_id, start, end in [(id_, a, b), (id_ + '_reverse', b, a)]:
                ET.SubElement(edges, 'edge', id=edge_id, **{'from': start, 'to': end}, numLanes='2', speed='13.89', name='人民路-' + id_)
        for name, root in [('nodes.nod.xml', nodes), ('edges.edg.xml', edges)]:
            ET.ElementTree(root).write(self.directory / name, encoding='utf-8', xml_declaration=True)
        subprocess.run([str(find_binary('netconvert')), '--node-files', str(self.directory/'nodes.nod.xml'),
            '--edge-files', str(self.directory/'edges.edg.xml'), '--output-file', str(self.source),
            '--output.street-names', 'true'], check=True, capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        self.runtime = SimpleNamespace(netconvert_binary='netconvert', sumo_home='')

    async def edit(self, operation, **kwargs):
        parameters = EditParameters(source_file=str(self.source), source_sha256=self.sha, operation=operation, **kwargs)
        result = await edit_network(parameters, self.directory / ('输出-' + operation), self.runtime, '1.0.0')
        self.assertEqual(self.original, self.source.read_bytes())
        root = ET.parse(result.artifacts['network']).getroot()
        self.assertEqual('SUCCESS', result.metadata['status'])
        self.assertTrue(result.metadata['validation']['sumo_load']['status'] == 'pass')
        self.assertEqual(2, len(list(result.artifacts['network'].parent.iterdir())))
        for edge in root.findall('edge'):
            if edge.get('id') in {'east','north','west','south','east_reverse','north_reverse','west_reverse','south_reverse'}:
                self.assertTrue(edge.get('name', '').startswith('人民路'))
        return root, result

    async def test_set_speed_on_exact_lane(self):
        root, _ = await self.edit('set_speed', lane_ids=['east_0'], speed_kmh=36)
        edge = root.find("edge[@id='east']")
        self.assertEqual(10, float(edge.find("lane[@index='0']").get('speed')))
        self.assertAlmostEqual(13.89, float(edge.find("lane[@index='1']").get('speed')), places=2)

    async def test_delete_edges(self):
        root, _ = await self.edit('delete_edges', edge_ids=['east'])
        self.assertIsNone(root.find("edge[@id='east']"))
        self.assertIsNotNone(root.find("edge[@id='east_reverse']"))

    def test_reject_unrelated_turn_or_priority_drift(self):
        from copy import deepcopy
        from backend.infrastructure.sumo.network_edit import _check_lanes
        base=ET.fromstring(self.original)
        for variant in ('state','missing'):
            modified=deepcopy(base)
            link=next(c for c in modified.findall('connection') if c.get('from')=='north' and c.get('to')=='west')
            if variant=='missing':
                modified.remove(link)
            else:
                link.set('state','m' if link.get('state')!='m' else 'M')
            with self.assertRaises(ValueError):
                _check_lanes(base,modified,{'east'},2)

    def test_cannot_merge_links_controlled_by_different_phases(self):
        from copy import deepcopy
        from backend.infrastructure.sumo.network_edit import _check_lanes
        original = ET.fromstring(self.original)
        phase = original.find('tlLogic/phase')
        phase.set('state','GGGr')
        modified = deepcopy(original)
        modified.find("connection[@from='east'][@fromLane='1']").set('linkIndex','2')
        with self.assertRaisesRegex(ValueError,'信号'):
            _check_lanes(original,modified,{'east'},2)

    def test_signal_mapping_and_vehicle_permissions_cannot_drift(self):
        from copy import deepcopy
        from backend.infrastructure.sumo.network_edit import _check_lanes
        original = ET.fromstring(self.original)
        for change in ('signal','access'):
            with self.subTest(change=change), self.assertRaises(ValueError):
                modified = deepcopy(original)
                if change=='signal':
                    modified.find("connection[@from='east']").set('linkIndex','0')
                else:
                    modified.find("edge[@id='east']/lane").set('allow','bus')
                _check_lanes(original,modified,{'east'},2)

    async def test_terminal_uturn_kept_without_inventing_other_turns(self):
        subprocess.run(['netgenerate','--grid','--grid.number','3','--grid.length','400',
                        '--grid.attach-length','400','--default.lanenumber','2',
                        '-o',str(self.source)],check=True,capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        r = ET.fromstring(self.original)
        target = 'left2A2'
        def turns(net):
            return {(c.get('from'),c.get('to')) for c in net.findall("connection[@dir='t']") if not c.get('from').startswith(':')}
        self.assertTrue(any(x[1]==target for x in turns(r)))
        edited,_ = await self.edit('set_lane_count',edge_ids=[target],num_lanes=3)
        self.assertEqual(turns(r),turns(edited))

    async def test_requested_straight_keeps_left_destination(self):
        subprocess.run(['netgenerate','--grid','--grid.number','3','--grid.length','400',
                        '--grid.attach-length','400','--default.lanenumber','3','--no-turnarounds',
                        '-o',str(self.source)],check=True,capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        root, _ = await self.edit('set_lane_count',edge_ids=['left2A2'],num_lanes=4,new_lane_turn='straight')
        self.assertEqual({'s'},{c.get('dir') for c in root.findall("connection[@from='left2A2'][@fromLane='3']")})
        self.assertTrue(root.findall("connection[@from='left2A2'][@to='A2top0']"))

    async def test_removed_exit_reassigns_remaining_lanes(self):
        subprocess.run(['netgenerate','--grid','--grid.number','3','--grid.length','400',
                        '--grid.attach-length','400','--default.lanenumber','4','--no-turnarounds',
                        '-o',str(self.source)],check=True,capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        original=ET.fromstring(self.original)
        def movements(net):
            return {(c.get('from'),c.get('to')) for c in net.findall('connection') if not c.get('from').startswith(':')}
        root,_ = await self.edit('delete_edges', edge_ids=['A2top0'])
        self.assertEqual({k for k in movements(original) if 'A2top0' not in k},movements(root))
        self.assertEqual({'0','1','2','3'}, {c.get('fromLane') for c in root.findall("connection[@from='left2A2']")})

    async def test_new_left_turn_only(self):
        await self.test_grid_lane_growth_keeps_turns_and_priorities('left')

    async def test_grid_lane_growth_keeps_turns_and_priorities(self, turn=None):
        subprocess.run([str(find_binary('netgenerate')), '--grid','--grid.number','4','--grid.length','400',
            '--grid.attach-length','400','--default.lanenumber','3','--default-junction-type','priority',
            '--no-turnarounds','-o',str(self.source)],check=True,capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        from backend.infrastructure.logging import logger
        records = []
        handle = logger.add(lambda m: records.append(m.record['message']), level='INFO')
        try:
            root, result = await self.edit('set_lane_count', edge_ids=['left2A2'],num_lanes=4,new_lane_turn=turn)
        finally:
            logger.remove(handle)
        messages = '\n'.join(records)
        for expected in ('[修改准备]', '[属性修改]', '[路网重建]', '[差异分析]', '[路网校验]', '[路径探测]', '[连接核对]'):
            self.assertIn(expected, messages)
        probe = result.metadata['validation']['routeability']
        self.assertEqual(result.metadata['quality_status'], 'pass')
        self.assertEqual(probe['routed'], 24)
        self.assertTrue(any('left2A2' == p['origin'] for p in probe['probes']))
        comparison = result.metadata['validation']['connectivity']['classes']['passenger']['comparison']
        self.assertTrue(comparison['exhaustive'])
        self.assertEqual((comparison['before'], comparison['after'], comparison['lost']), (4048, 4048, 0))
        self.assertIn('[修改复核]', messages)
        def links(r):
            return {tuple(x.get(k) for k in ('from','to','fromLane','toLane')):(x.get('dir'),x.get('state'))
                    for x in r.findall('connection') if not x.get('from').startswith(':')}
        before,after=links(ET.fromstring(self.original)),links(root)
        self.assertEqual(320,len(before))
        self.assertEqual({k:v for k,v in before.items() if k[0]!='left2A2'},
                         {k:v for k,v in after.items() if k[0]!='left2A2'})
        self.assertEqual({(k[0],k[1],v[0]) for k,v in before.items()},
                         {(k[0],k[1],v[0]) for k,v in after.items()})
        self.assertFalse([k for k,v in after.items() if v[0]=='t'])
        self.assertEqual({'l'}, {v[0] for k,v in after.items() if k[0]=='left2A2' and k[2]=='3'})
        self.assertEqual({'s'}, {v[0] for k,v in after.items() if k[0]=='left2A2' and k[2]=='2'})
        self.assertEqual({'0','1','2'}, {k[3] for k in after if k[:2]==('left2A2','A2B2')})
        self.assertEqual(4,len(root.find("edge[@id='left2A2']").findall("lane")))
        # Drive each of the five allowed movements, including the migrated left turn.
        routes = ET.Element('routes')
        for i, (idx, dest) in enumerate([(3,'A2A3'),(2,'A2B2'),(1,'A2B2'),(0,'A2B2'),(0,'A2A1')]):
            v = ET.SubElement(routes,'vehicle',id=str(i),depart=str(i*8),departLane=str(idx))
            ET.SubElement(v,'route',edges=f'left2A2 {dest}')
        route_path = self.directory/'probe.rou.xml'
        trips = self.directory/'trips.xml'
        ET.ElementTree(routes).write(route_path)
        driven = subprocess.run(['sumo','-n',str(result.artifacts['network']),'-r',str(route_path),
                        '--tripinfo-output',str(trips),'--end','300','--time-to-teleport','-1'],
                       capture_output=True)
        self.assertEqual(0,driven.returncode,driven.stderr.decode(errors='replace'))
        self.assertEqual({'0','1','2','3','4'}, {v.get('id') for v in ET.parse(trips).findall('tripinfo')})
        self.source = result.artifacts['network']
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        speed,_ = await self.edit('set_speed',edge_ids=['A1A2'],speed_kmh=30)
        self.assertEqual(after,links(speed))
        access,_ = await self.edit('set_permissions',lane_ids=['A1A2_0'],disallow=['truck'])
        self.assertEqual(after,links(access))

    async def test_set_lane_count(self):
        root, _ = await self.edit('set_lane_count', edge_ids=['east'], num_lanes=1)
        self.assertEqual(1, len(root.find("edge[@id='east']").findall('lane')))
        self.assertEqual(2, len(root.find("edge[@id='east_reverse']").findall('lane')))
        original = ET.fromstring(self.original)
        phases = lambda r: [(p.get('duration'),p.get('state')) for p in r.findall('tlLogic/phase')]
        self.assertEqual(phases(original),phases(root))
        self.assertTrue(root.find("connection[@from='east']").get('tl'))

    async def test_lane_growth_at_internal_approach_and_exit(self):
        subprocess.run(['netgenerate','--grid','--grid.number','4','--grid.length','400',
            '--grid.attach-length','400','--default.lanenumber','3','--no-turnarounds',
            '-o',str(self.source)],check=True,capture_output=True)
        self.original = self.source.read_bytes()
        self.sha = hashlib.sha256(self.original).hexdigest()
        root, _ = await self.edit('set_lane_count',edge_ids=['B1B2'],num_lanes=4)
        self.assertEqual({'l'}, {c.get('dir') for c in root.findall("connection[@from='B1B2'][@fromLane='3']")})
        self.assertTrue(root.findall("connection[@to='B1B2'][@toLane='3']"))
        def outside(net):
            return {tuple(c.get(a) for a in ('from','to','fromLane','toLane','dir','state'))
                    for c in net.findall('connection') if not c.get('from').startswith(':')
                    and 'B1B2' not in (c.get('from'),c.get('to'))}
        self.assertEqual(outside(ET.fromstring(self.original)),outside(root))


    async def test_set_permissions(self):
        root, _ = await self.edit('set_permissions', lane_ids=['east_0'], allow=['bus', 'bicycle'])
        self.assertEqual({'bus','bicycle'}, set(root.find("edge[@id='east']/lane[@index='0']").get('allow').split()))
        self.assertIsNone(root.find("edge[@id='east']/lane[@index='1']").get('allow'))

    async def test_set_oneway_explicit_direction(self):
        root, _ = await self.edit('set_oneway', edge_ids=['east','east_reverse'], keep_edge_ids=['east'])
        self.assertIsNotNone(root.find("edge[@id='east']"))
        self.assertIsNone(root.find("edge[@id='east_reverse']"))

    async def test_set_connections(self):
        original = ET.fromstring(self.original)
        connection = next(c for c in original.findall('connection') if c.get('from') == 'east' and not c.get('to','').startswith(':'))
        entry = dict(from_edge=connection.get('from'), to_edge=connection.get('to'),
            from_lane=int(connection.get('fromLane')), to_lane=int(connection.get('toLane')), action='delete')
        root, _ = await self.edit('set_connections', connections=[entry])
        self.assertFalse(any(c.get('from') == entry['from_edge'] and c.get('to') == entry['to_edge']
            and c.get('fromLane') == str(entry['from_lane']) and c.get('toLane') == str(entry['to_lane'])
            for c in root.findall('connection')))

    async def test_crop_exact_edges(self):
        root, _ = await self.edit('crop', crop_edge_ids=['east', 'east_reverse', 'north','north_reverse'])
        self.assertEqual({'east','east_reverse','north','north_reverse'}, {e.get('id') for e in root.findall('edge') if e.get('function') != 'internal'})

    async def test_add_edge_explicit_straight_geometry(self):
        root, _ = await self.edit('add_edge', new_edge=dict(id='new_road', from_junction='n0', to_junction='n2',
            num_lanes=1, speed_kmh=30, name='新增大道', geometry='straight', bidirectional=True))
        self.assertEqual('新增大道', root.find("edge[@id='new_road']").get('name'))
        self.assertIsNotNone(root.find("edge[@id='-new_road']"))

    def test_scope_rejects_wrong_result_even_when_network_still_loads(self):
        from backend.infrastructure.sumo.network_edit import _check_edit_scope
        plan = dict(edge_ids=['east'])
        diff = dict(added_edges=[], deleted_edges=[], changed_edges={})
        source = ET.fromstring(self.original)
        params = SimpleNamespace(operation='set_speed', speed_kmh=30, edge_ids=['east'], lane_ids=[])
        with self.assertRaisesRegex(ValueError, '限速'):
            _check_edit_scope(params, plan, diff, source, source)
        with self.assertRaisesRegex(ValueError, '修改范围'):
            _check_edit_scope(params, plan, dict(diff, deleted_edges=['north']), source, source)

    async def test_stale_hash_and_invalid_ids_do_not_publish_network(self):
        for sha, edge in [('0'*64, 'east'), (self.sha, 'missing')]:
            output = self.directory / ('失败-' + edge)
            p = EditParameters(source_file=str(self.source), source_sha256=sha, operation='set_speed', edge_ids=[edge], speed_kmh=20)
            with self.assertRaises(ValueError):
                await edit_network(p, output, self.runtime, '1.0.0')
            self.assertFalse(list(output.glob('*.net.xml')) if output.exists() else [])
        self.assertEqual(self.original, self.source.read_bytes())

    def test_invalid_parameters(self):
        base = dict(source_file=str(self.source), source_sha256=self.sha, operation='set_speed')
        for extra in [dict(speed_kmh=-1), dict(num_lanes=True), dict(surprise='x'), dict(allow=['wrong-class'])]:
            with self.assertRaises(ValueError):
                EditParameters(**base, **extra)
        with self.assertRaises(ValueError):
            EditParameters(**base, edge_ids=['east']).validate_complete()


if __name__ == '__main__':
    unittest.main()
