import unittest
import tempfile
from pathlib import Path
from backend.simulation.output_paths import OutputStore


class CustomOutputTests(unittest.TestCase):
    def test_custom_directory_reuse_is_owned_and_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / 'chosen'
            target.mkdir()
            other = target / 'existing.txt'
            other.write_text('keep')
            store = OutputStore(root / 'outputs')
            directory, binding = store.allocate_custom('U1', str(target), 'network-1')
            self.assertEqual(target.resolve(), directory)
            self.assertEqual(directory, store.resolve(__import__('hashlib').sha256(b'U1').hexdigest(), 'network-1', str(directory), binding))
            with self.assertRaises(ValueError):
                store.resolve(__import__('hashlib').sha256(b'U2').hexdigest(), 'network-1', str(directory), binding)
            self.assertEqual('keep', other.read_text())
            self.assertTrue(binding['manifest_name'].startswith('manifest_'))


class FailedCustomSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_failure_never_removes_preexisting_custom_directory(self):
        from unittest.mock import AsyncMock, Mock
        from backend.simulation.jobs import NetworkJobManager
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            scalar=AsyncMock(return_value=None)
            flush=AsyncMock(side_effect=RuntimeError('injected database failure'))
            rollback=AsyncMock()
            add_all=Mock()
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            chosen=root/'user-existing-empty-folder'
            chosen.mkdir()
            manager=NetworkJobManager(lambda:Session(),root/'outputs',None)
            manager._started=True
            with self.assertRaisesRegex(RuntimeError,'injected'):
                await manager.submit_network('alice',{'output_dir':str(chosen)},'request', session_id='session-a')
            self.assertTrue(chosen.is_dir(),'Database failure must preserve the user-owned directory')


if __name__ == '__main__':
    unittest.main()
