"""Every managed generated resource belongs to an explicit conversation."""
from pathlib import Path
import tempfile
import unittest

from backend.simulation.jobs import NetworkJobManager
from backend.simulation.output_paths import OutputStore
from backend.simulation.resources import owner_key


class RequiredSessionTests(unittest.IsolatedAsyncioTestCase):
    def test_output_allocation_rejects_missing_or_invalid_session_before_writing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'outputs'
            store = OutputStore(root)
            for session_id in (None, '', '../outside', 'a/b', 'x' * 81):
                with self.subTest(session_id=session_id), self.assertRaises((TypeError, ValueError)):
                    store.allocate('alice', session_id=session_id)
            self.assertFalse(root.exists())

    def test_output_resolver_rejects_the_obsolete_sessionless_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = OutputStore(Path(temporary))
            owner = owner_key('alice')
            path = store.root / ('alice__' + owner[:12]) / 'output_20261215_120000_000001'
            path.mkdir(parents=True)
            with self.assertRaises(ValueError):
                store.resolve(owner, 'n1', str(path))
            current = store.allocate('alice', session_id='session-a')
            self.assertEqual('session-a', current.parent.name)
            self.assertEqual(current, store.resolve(owner, 'n2', str(current)))

    async def test_job_rejects_missing_session_before_database_or_directory_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = NetworkJobManager(None, Path(temporary) / 'outputs', None)
            for session_id in (None, '', '../outside'):
                with self.subTest(session_id=session_id), self.assertRaisesRegex(ValueError, 'session'):
                    await manager.submit_network('alice', {'network_type': 'simplified', 'nx': 3, 'ny': 3,
                                                          'road_length_m': 100, 'lanes': 1}, 'r1', session_id=session_id)
            self.assertFalse(manager.workspace_root.exists())


if __name__ == '__main__':
    unittest.main()
