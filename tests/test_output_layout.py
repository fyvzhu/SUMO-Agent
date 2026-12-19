import importlib
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.infrastructure.sumo import real_network as rn
from backend.simulation.resources import owner_key
from backend.skill_runtime.models import RealNetworkParameters


class OutputLayoutTests(unittest.TestCase):
    def store(self, root):
        self.assertIsNotNone(importlib.util.find_spec('backend.simulation.output_paths'), 'One output path allocator/resolver is required')
        module = importlib.import_module('backend.simulation.output_paths')
        return module.OutputStore(root)

    def test_new_runs_use_safe_owner_and_only_microsecond_timestamp(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.store(Path(temp) / 'outputs')
            path = store.allocate('U0001', session_id='session-a')
            self.assertTrue(path.is_dir())
            self.assertEqual('session-a', path.parent.name)
            self.assertRegex(path.parent.parent.name, r'^U0001__[0-9a-f]{12}$')
            self.assertRegex(path.name, r'^output_\d{8}_\d{6}_\d{6}$')
            self.assertEqual(path, store.resolve(owner_key('U0001'), 'network-id', str(path)))

    def test_equal_clock_ticks_allocate_distinct_empty_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.store(Path(temp) / 'outputs')
            now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
            with patch('backend.simulation.output_paths.now_shanghai', return_value=now):
                first, second = store.allocate('U0001', session_id='session-a'), store.allocate('U0001', session_id='session-a')
            self.assertNotEqual(first, second)
            self.assertEqual([], list(first.iterdir()))
            self.assertEqual([], list(second.iterdir()))

    def test_resolver_rejects_other_owner_and_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.store(Path(temp) / 'outputs')
            path = store.allocate('U0001', session_id='session-a')
            with self.assertRaises(ValueError):
                store.resolve(owner_key('other'), 'network-id', str(path))
            with self.assertRaises(ValueError):
                store.resolve(owner_key('U0001'), 'network-id', str(Path(temp) / 'outside'))
            malicious = store.allocate('../../CON', session_id='session-a')
            self.assertTrue(malicious.is_relative_to(store.root))

    def test_old_unbound_saved_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            old = Path(temp) / 'workspace' / owner_key('U0001') / 'old-network'
            old.mkdir(parents=True)
            store = self.store(Path(temp) / 'outputs')
            with self.assertRaises(ValueError):
                store.resolve(owner_key('U0001'), 'old-network', str(old))


class FlatSkillOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_road_phase_has_manifest_and_two_timestamped_xml_files(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / 'output_20261208_213015_123456'
            async def fake_process(command, log_file=None):
                if '--version' in command:
                    return 'SUMO netconvert test\n'
                Path(command[command.index('--output-file') + 1]).write_text(
                    (Path(__file__).resolve().parents[1] / 'backend/sumo_skills/real-network-generation-skill/assets/tiny-valid.net.xml')
                    .read_text(encoding='utf-8'), encoding='utf-8')
                if log_file:
                    Path(log_file).write_text('converted', encoding='utf-8')
                return 'converted'
            with patch.object(rn, 'find_netconvert', return_value=Path(sys.executable)), \
                 patch.object(rn, '_request', AsyncMock(return_value=(Path(__file__).parent / 'fixtures/roads.osm.xml').read_bytes())), \
                 patch.object(rn, 'run_process', fake_process):
                result = await rn.generate_real_network(RealNetworkParameters(area_mode='bbox', bbox=[0,0,0.01,0.01], network_name='custom'),
                    directory, '', '', 1, 'test-agent', 'test')
            self.assertEqual({'manifest.json', 'real_network_20261208_213015_123456.osm.xml',
                              'real_network_20261208_213015_123456.net.xml'}, {p.name for p in directory.iterdir()})
            manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
            self.assertIs(True, manifest['validated'])
            self.assertEqual('pending',manifest['background']['status'])
            self.assertEqual('custom', manifest['parameters']['network_name'])
            self.assertEqual('converted', manifest['conversion_log'])
            self.assertEqual(directory / 'manifest.json', result.artifacts['metadata'])
            self.assertEqual(directory / 'manifest.json', result.artifacts['log'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
