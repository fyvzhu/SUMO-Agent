"""Conditioning checks use native installed SUMO, with isolated temporary inputs."""
import asyncio
import hashlib
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.process_runner import run_process
from backend.infrastructure.sumo import network_processing as processing


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def movements(root):
    return {(c.get('from'), c.get('to'), c.get('fromLane'), c.get('toLane'))
            for c in root.findall('connection') if not c.get('from', '').startswith(':')}


class NetworkProcessingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.backups = self.directory / 'backups'
        self.path = self.directory / 'candidate.net.xml'

    async def asyncTearDown(self):
        self.temporary.cleanup()

    async def build(self, disconnected=False, bus_only=False, tls=False):
        nodes, edges, connections = ET.Element('nodes'), ET.Element('edges'), ET.Element('connections')
        for group in range(2 if disconnected or bus_only else 1):
            prefix = f'g{group}'
            points = [(0, 0), (100, 0), (100, 100), (0, 100)]
            for i, (x, y) in enumerate(points):
                ET.SubElement(nodes, 'node', id=f'{prefix}n{i}', x=str(x + group * 500), y=str(y),
                              type='traffic_light' if tls and i == 0 else 'priority')
            for i in range(4):
                ET.SubElement(edges, 'edge', id=f'{prefix}e{i}', **{'from': f'{prefix}n{i}',
                    'to': f'{prefix}n{(i+1)%4}', 'speed': '10', 'numLanes': '1',
                    'name': f'中文道路{group}-{i}', 'allow': 'bus' if bus_only and group == 1 else 'passenger bus pedestrian'})
                ET.SubElement(connections, 'connection', **{'from': f'{prefix}e{i}',
                    'to': f'{prefix}e{(i+1)%4}', 'fromLane': '0', 'toLane': '0'})
        for name, root in [('nodes.nod.xml', nodes), ('edges.edg.xml', edges), ('turns.con.xml', connections)]:
            ET.ElementTree(root).write(self.directory / name, encoding='utf-8', xml_declaration=True)
        await run_process([str(find_binary('netconvert')), '--node-files', str(self.directory / 'nodes.nod.xml'),
            '--edge-files', str(self.directory / 'edges.edg.xml'), '--connection-files', str(self.directory / 'turns.con.xml'),
            '--output.street-names', 'true', '--output-file', str(self.path)])

    async def condition(self, **kwargs):
        return await processing.condition_network(self.path, ['passenger'], backup_root=self.backups, **kwargs)

    async def test_final_history_retries_windows_sharing_violation_after_validation(self):
        await self.build()
        original = processing.os.replace
        attempts = []

        def locked(source, target):
            target = Path(target)
            if target.parent == self.backups and target.suffix == '.json' and target.exists():
                attempts.append(json.loads(target.read_text(encoding='utf-8'))['status'])
                if len(attempts) == 1:
                    error = PermissionError('sharing violation')
                    error.winerror = 5
                    raise error
            original(source, target)

        with patch.object(processing.os, 'replace', locked):
            result = await self.condition()
        self.assertEqual(attempts, ['processing', 'processing'])
        saved = json.loads(Path(result['history_file']).read_text(encoding='utf-8'))
        self.assertEqual(saved['validation']['sumo_load']['status'], 'pass')
        self.assertEqual(saved['final_sha256'], digest(self.path))
        self.assertFalse(list(self.backups.glob('*.tmp')))

    async def test_disconnected_largest_core_native_validation_and_persistent_backup(self):
        await self.build(disconnected=True)
        original = self.path.read_bytes()
        report = await self.condition()
        self.assertEqual('applied', report['connected_core']['status'])
        self.assertEqual((8, 4), (report['connected_core']['before_edges'], report['connected_core']['after_edges']))
        self.assertEqual('pass', report['validation']['sumo_load']['status'])
        self.assertEqual(1, report['validation']['connectivity']['classes']['passenger']['weak_components'])
        self.assertEqual(original, Path(report['backup_file']).read_bytes())
        self.assertEqual(digest(self.path), report['final_sha256'])
        self.assertEqual({'candidate.net.xml', 'backups', 'nodes.nod.xml', 'edges.edg.xml', 'turns.con.xml'},
                         {p.name for p in self.directory.iterdir()})
        self.assertEqual(4, len(report['connected_core']['discarded_edges']))
        self.assertEqual(4, len(report['connected_core']['kept_edges']))
        self.assertTrue(list(self.backups.glob('**/*.json')))
        names = [e.get('name') for e in ET.parse(self.path).getroot().findall('edge') if e.get('from')]
        self.assertEqual([f'中文道路0-{i}' for i in range(4)], names)

    async def test_valid_connected_network_needs_no_repair_and_keeps_bytes(self):
        await self.build(tls=True)
        original = self.path.read_bytes()
        report = await self.condition()
        self.assertEqual('not_needed', report['connection_repair']['status'])
        self.assertEqual('not_needed', report['connected_core']['status'])
        self.assertEqual(original, self.path.read_bytes())

    async def test_explicit_missing_connection_is_rebuilt_preserving_other_turns_tls_and_names(self):
        await self.build(tls=True)
        root = ET.parse(self.path).getroot()
        original_movements = movements(root)
        # Remove an unsignalized movement; internal paths may remain in an unpublished candidate.
        root.remove(next(c for c in root.findall('connection') if c.get('from') == 'g0e1'))
        ET.ElementTree(root).write(self.path, encoding='utf-8', xml_declaration=True)
        report = await self.condition(connection_patch=[{'from_edge': 'g0e1', 'to_edge': 'g0e2',
            'from_lane': 0, 'to_lane': 0, 'action': 'add'}])
        after = ET.parse(self.path).getroot()
        self.assertEqual('applied', report['connection_repair']['status'])
        self.assertEqual(1, report['connection_repair']['counts']['added'])
        self.assertEqual(original_movements, movements(after))
        self.assertEqual([ET.tostring(t) for t in root.findall('tlLogic')],
                         [ET.tostring(t) for t in after.findall('tlLogic')])
        self.assertTrue(all(e.get('name', '').startswith('中文道路') for e in after.findall('edge') if e.get('from')))
        self.assertEqual('pass', report['validation']['sumo_load']['status'])

    async def test_cross_junction_patch_fails_without_replacing_candidate(self):
        await self.build()
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            await self.condition(connection_patch=[{'from_edge': 'g0e0', 'to_edge': 'g0e2',
                'from_lane': 0, 'to_lane': 0, 'action': 'add'}])
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(1, len(list(self.backups.glob('*.net.xml'))))

    async def test_invalid_lane_patch_fails_without_replacing_candidate(self):
        await self.build()
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            await self.condition(connection_patch=[{'from_edge': 'g0e0', 'to_edge': 'g0e1',
                'from_lane': 8, 'to_lane': 0, 'action': 'add'}])
        self.assertEqual(original, self.path.read_bytes())

    async def test_requested_bus_only_edges_are_preserved(self):
        await self.build(disconnected=True, bus_only=True)
        report = await processing.condition_network(self.path, ['passenger', 'bus', 'pedestrian'], backup_root=self.backups)
        root = ET.parse(self.path).getroot()
        self.assertIn('g1e0', {e.get('id') for e in root.findall('edge')})
        self.assertEqual(8, report['validation']['statistics']['edges'])
        self.assertEqual(8, report['validation']['permissions']['usable_edges']['bus'])

    async def test_multimodal_shared_edges_still_extract_passenger_core(self):
        await self.build(disconnected=True)
        report = await processing.condition_network(self.path, ['passenger', 'bus', 'pedestrian'], backup_root=self.backups)
        self.assertEqual('applied', report['connected_core']['status'])
        self.assertEqual(4, report['connected_core']['after_edges'])
        self.assertEqual({'passenger': 8, 'bus': 8, 'pedestrian': 8}, report['connected_core']['before_usable_edges_by_class'])
        self.assertEqual({'passenger': 4, 'bus': 4, 'pedestrian': 4}, report['connected_core']['after_usable_edges_by_class'])

    async def test_existing_add_is_an_idempotent_no_repair(self):
        await self.build()
        original = self.path.read_bytes()
        report = await self.condition(connection_patch=[{'from_edge': 'g0e0', 'to_edge': 'g0e1',
            'from_lane': 0, 'to_lane': 0, 'action': 'add'}])
        self.assertEqual('not_needed', report['connection_repair']['status'])
        self.assertEqual(original, self.path.read_bytes())

    async def test_scoped_edit_can_skip_core_extraction(self):
        await self.build(disconnected=True)
        original = self.path.read_bytes()
        report = await self.condition(extract_core=False)
        self.assertEqual('not_requested', report['connected_core']['status'])
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(8, report['validation']['statistics']['edges'])

    async def test_automated_invalid_lane_connection_is_removed_without_inventing_turns(self):
        await self.build()
        root = ET.parse(self.path).getroot()
        expected = movements(root)
        ET.SubElement(root, 'connection', **{'from': 'g0e0', 'to': 'g0e1', 'fromLane': '99', 'toLane': '0'})
        ET.ElementTree(root).write(self.path, encoding='utf-8', xml_declaration=True)
        report = await self.condition()
        self.assertEqual('applied', report['connection_repair']['status'])
        self.assertEqual(1, report['connection_repair']['counts']['invalid_removed'])
        self.assertEqual(expected, movements(ET.parse(self.path).getroot()))
        self.assertEqual('pass', report['validation']['sumo_load']['status'])

    async def test_deleting_one_turn_keeps_other_movements_on_same_approach(self):
        await run_process([str(find_binary('netgenerate')), '--grid', '--grid.number', '3',
            '--output-file', str(self.path)])
        root = ET.parse(self.path).getroot()
        by_source = {}
        for connection in root.findall('connection'):
            if not connection.get('from', '').startswith(':'):
                by_source.setdefault(connection.get('from'), []).append(connection)
        target = next(rows[0] for rows in by_source.values() if len(rows) >= 3)
        expected = movements(root) - {(target.get('from'), target.get('to'), target.get('fromLane'), target.get('toLane'))}
        report = await self.condition(extract_core=False, connection_patch=[{'from_edge': target.get('from'),
            'to_edge': target.get('to'), 'from_lane': int(target.get('fromLane')), 'to_lane': int(target.get('toLane')), 'action': 'delete'}])
        self.assertEqual(1, report['connection_repair']['counts']['deleted'])
        self.assertEqual(expected, movements(ET.parse(self.path).getroot()))

    async def test_failed_native_rebuild_does_not_replace_candidate(self):
        await self.build(disconnected=True)
        original = self.path.read_bytes()
        with patch.object(processing, 'run_process', side_effect=RuntimeError('native failed')):
            with self.assertRaises(RuntimeError):
                await self.condition()
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(original, next(self.backups.glob('*.net.xml')).read_bytes())
        history = json.loads(next(self.backups.glob('**/*.json')).read_text(encoding='utf-8'))
        self.assertEqual('failed', history['status'])

    async def test_cancellation_does_not_replace_candidate(self):
        await self.build(disconnected=True)
        original = self.path.read_bytes()
        with patch.object(processing, 'run_process', side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await self.condition()
        self.assertEqual(original, self.path.read_bytes())
        history = json.loads(next(self.backups.glob('**/*.json')).read_text(encoding='utf-8'))
        self.assertEqual('cancelled', history['status'])


if __name__ == '__main__':
    unittest.main()
