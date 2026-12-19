"""Native directional routing checks and controlled failure cases."""
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from backend.infrastructure.sumo.network_topology import RoadTopology, compare_edit
from backend.infrastructure.sumo.route_probes import diagnose

from backend.infrastructure.sumo import validation as v
from backend.infrastructure.sumo.environment import find_binary


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.net = Path(tmp.name) / 'grid.net.xml'
        subprocess.run([str(find_binary('netgenerate')), '--grid', '--grid.number', '4',
                        '--grid.attach-length', '400', '--grid.length', '400',
                        '--default.lanenumber', '3', '--no-turnarounds', '-o', str(self.net)],
                       check=True, capture_output=True)

    async def test_open_grid(self):
        report = await v.validate_network(self.net, ['passenger'])
        self.assertEqual(report['status'], 'pass')
        stats = report['connectivity']['classes']['passenger']
        self.assertEqual((stats['strong_components'], stats['core_components']), (33, 1))
        self.assertEqual((stats['entries'], stats['exits'], stats['interior']), (16, 16, 48))
        self.assertEqual(stats['boundary_reachable'], 256)
        probes = report['routeability']
        self.assertEqual((probes['submitted'], probes['routed'], probes['unresolved']), (24, 24, 0))
        self.assertEqual(len({(p['origin'],p['destination']) for p in probes['probes']}), 24)
        self.assertTrue({'entry_exit', 'entry_internal', 'internal_exit', 'internal'} <=
                        {p['category'] for p in probes['probes']})

    async def test_missing_internal_turns_not_a_boundary(self):
        root = ET.parse(self.net).getroot()
        for c in root.findall("connection[@from='A1A2']"):
            root.remove(c)
        broken = RoadTopology(root, 'passenger')
        stats = broken.diagnostics()
        self.assertEqual(stats['status'], 'review_required')
        self.assertEqual(stats['exits'], 16)
        self.assertIn('A1A2', stats['unexpected_endpoints'])
        before = RoadTopology(ET.parse(self.net).getroot(), 'passenger')
        change = compare_edit(before, broken, {'operation':'set_lane_count'}, [])
        self.assertGreater(change['unexpected_lost'], 0)
        self.assertGreater(change['unexpected_turns'], 0)
        self.assertEqual(change['status'], 'review_required')
        ET.ElementTree(root).write(self.net, encoding='utf-8')
        # SUMO can reject a missing turn if the internal lane still references it.
        with self.assertRaises(v.NetworkValidationError) as err:
            await v.validate_network(self.net, ['passenger'])
        self.assertEqual(err.exception.report['connectivity']['status'], 'review_required')

    async def test_multiple_classes(self):
        report = await v.validate_network(self.net, ['bus', 'passenger'])
        self.assertEqual(report['status'], 'pass')
        probes = report['routeability']['probes']
        for kind in ('bus','passenger'):
            self.assertEqual(sum(p['vehicle_class']==kind for p in probes),12)

    def test_class_specific_turn_permission_and_expected_edits(self):
        root = ET.parse(self.net).getroot()
        before = RoadTopology(root, 'passenger')
        for c in root.findall("connection[@from='A1A2']"):
            c.set('disallow', 'passenger')
        after = RoadTopology(root, 'passenger')
        self.assertEqual(after.graph['A1A2'], set())
        self.assertTrue(RoadTopology(root, 'bus').graph['A1A2'])
        delta = compare_edit(before, after, {'operation':'set_permissions', 'edge_ids':['A1A2']}, [])
        self.assertGreater(delta['lost'], 0)
        self.assertEqual(delta['unexpected_lost'], 0)

    async def test_native_disconnected_pair_and_partial_result(self):
        items = {'probe_1':dict(origin='A0left0', destination='A2left2', vehicle_class='passenger'),
                 'probe_2':dict(origin='left0A0', destination='A2left2', vehicle_class='passenger')}
        result = await diagnose(find_binary('duarouter'), self.net, self.net.parent, items, v._tool)
        self.assertEqual((result['routed'], result['unreachable'], result['unresolved']), (1,1,0))
        self.assertFalse(result['batch_completed'])
        self.assertEqual(result['status'], 'advisory')

    async def test_partial_file_retries_only_missing_id(self):
        calls = []
        async def tool(command, directory, name, **kwargs):
            trips = ET.parse(command[command.index('--route-files') + 1]).findall('trip')
            ids = [t.get('id') for t in trips]
            calls.append(ids)
            out = Path(command[command.index('--output-file')+1])
            out.write_text('<routes><vehicle id="{}"><route edges="a b"/></vehicle></routes>'.format(ids[-1]))
            return dict(status='pass', log='')
        items = {k:dict(origin='a', destination='b', vehicle_class=k) for k in ['bus','truck']}
        result = await diagnose('duarouter', self.net, self.net.parent, items, tool)
        self.assertEqual(calls, [['bus','truck'],['bus']])
        self.assertEqual(result['routed'], 2)
        self.assertEqual(result['submitted'], 2)

    async def test_no_false_unreachable_on_tool_failure(self):
        for timeout in [True, False]:
            async def tool(*args, **kwargs):
                return dict(status='fail', error='timeout' if timeout else 'binary error', timeout=timeout)
            items = {'one':dict(origin='a', destination='b', vehicle_class='bus')}
            result = await diagnose('duarouter', self.net, self.net.parent, items, tool)
            self.assertEqual(result['unresolved'], 1)
            self.assertEqual(result['unreachable'], 0)
            self.assertEqual(result['timeout_count' if timeout else 'tool_error'], 1)

    def test_one_way_corridor_respects_direction(self):
        root = ET.Element('net')
        for i in range(6):
            edge = ET.SubElement(root, 'edge', id=str(i), **{'from':str(i), 'to':str(i+1)})
            ET.SubElement(edge, 'lane', index='0')
            if i:
                ET.SubElement(root,'connection',fromLane='0',toLane='0', **{'from':str(i-1),'to':str(i)})
        graph = RoadTopology(root,'passenger')
        self.assertEqual(graph.diagnostics()['status'],'pass')
        self.assertEqual(set(graph.sample(24)), {(str(a),str(b)) for a in range(6) for b in range(a+1,6)})

    async def test_invalid_endpoints(self):
        items = {'one': dict(origin='absent',destination='A1A2',vehicle_class='passenger')}
        result = await diagnose(find_binary('duarouter'), self.net, self.net.parent, items, v._tool)
        self.assertEqual(result['invalid_endpoint'],1,result['log'])
        self.assertEqual(result['unresolved'],0)

    async def test_public_diagnostics_sanitized(self):
        from backend.simulation.resources import public_metadata
        report = await v.validate_network(self.net, ['passenger'])
        view = public_metadata({'validation':report})
        check = view['validation']
        self.assertEqual(check['connectivity']['classes']['passenger']['boundary_reachable'],256)
        self.assertEqual(check['routeability']['unreachable'],0)
        self.assertNotIn('probes',check['routeability'])
        self.assertNotIn('command',check['routeability'])

    async def test_missing_diagnostic_tool_does_not_block_load(self):
        report = await v.validate_network(self.net, ['passenger'], duarouter_binary='nonexistent-router-247')
        self.assertEqual('pass', report['sumo_load']['status'])
        self.assertEqual('review_required', report['status'])
        self.assertEqual(24, report['routeability']['tool_error'])
        self.assertEqual(0, report['routeability']['unreachable'])

    async def test_local_unreachable_is_advisory_but_not_when_all_fail(self):
        from unittest.mock import patch
        pairs = {('left0A0','A2left2'): 'valid', ('A0left0','A2left2'): 'unreachable'}
        with patch.object(RoadTopology, 'sample', return_value=pairs):
            report = await v.validate_network(self.net, ['passenger'])
            self.assertEqual('advisory', report['status'])
            self.assertEqual(1, report['routeability']['unreachable'])
            self.assertEqual('advisory', report['routeability']['status'])
            del pairs[('left0A0','A2left2')]
            report = await v.validate_network(self.net, ['passenger'])
            self.assertEqual('review_required', report['status'])
