import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.infrastructure.sumo import real_network as rn
from backend.persistence.models.job_record import JobRecord
from backend.simulation.jobs import NetworkJobManager
from backend.simulation.resources import owner_key
from backend.skill_runtime.models import RealNetworkParameters


class Session:
    def __init__(self, job, network):
        self.job, self.network = job, network
        self.commit = AsyncMock()
        def rows():
            meta = json.loads(self.network.metadata_json)
            return [(self.job, self.network.output_dir, meta.get('quality_status'),
                     meta.get('edit_result'))]
        self.execute = AsyncMock(return_value=SimpleNamespace(all=rows))
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        pass
    async def get(self, model, key):
        return self.job if model is JobRecord else self.network
    async def scalars(self, statement):
        statuses = next(value for value in statement.compile().params.values() if isinstance(value, list))
        return SimpleNamespace(all=lambda: [self.job] if self.job.status in statuses else [])
    async def scalar(self, statement):
        return self.job


class WorkerManifestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = NetworkJobManager(None, Path(self.temp.name), None)
        self.directory = self.manager.output_store.allocate('U0001', session_id='session-a')
        self.old_time = datetime(2026, 1, 1, 12, 0, 0)
        self.job = SimpleNamespace(id='job', network_id='net', owner_id=owner_key('U0001'),
            status='RUNNING', progress='converting', error=None, parameters_json='{}',
            request_id='request', started_at=self.old_time,
            created_at=self.old_time, updated_at=self.old_time, finished_at=None)
        self.network = SimpleNamespace(id='net', output_dir=str(self.directory), status='RUNNING',
            metadata_json='{}', artifacts_json='{}', updated_at=self.old_time)
        self.session = Session(self.job, self.network)
        self.manager.session_factory = lambda: self.session

    async def test_repeated_terminal_cancel_preserves_original_finish_timestamp(self):
        self.job.status = self.network.status = 'CANCELED'
        self.job.finished_at = self.old_time
        await self.manager._finish('job', 'CANCELED', 'canceled')
        self.assertEqual(self.old_time, self.job.finished_at)
        self.assertEqual(self.old_time, self.job.updated_at)
        manifest = json.loads((self.directory / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual('2026-01-01T12:00:00Z', manifest['finished_at'])

    async def test_interrupted_reserved_job_gets_terminal_manifest(self):
        self.job.status = self.network.status = 'PENDING'
        await self.manager._interrupt('FAILED', 'interrupted', 'Application stopped')
        path = self.directory / 'manifest.json'
        self.assertTrue(path.is_file(), 'Recovery must reconcile even a queued reservation')
        self.assertEqual('FAILED', json.loads(path.read_text(encoding='utf-8'))['status'])

    async def test_manifest_failure_cannot_commit_success(self):
        with patch('backend.simulation.worker.write_manifest', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                await self.manager._finish('job', 'SUCCESS', 'completed', result=({}, {'validated': True}))
        self.session.commit.assert_not_awaited()

    async def test_restart_reconciles_previously_committed_cancellation(self):
        self.job.status = self.network.status = 'CANCELED'
        self.job.progress = 'canceled'
        self.job.finished_at = self.old_time
        await self.manager._interrupt('FAILED', 'interrupted', 'Application stopped')
        path = self.directory / 'manifest.json'
        self.assertTrue(path.is_file(), 'A committed cancellation must be reconciled after a crash')
        self.assertEqual('CANCELED', json.loads(path.read_text(encoding='utf-8'))['status'])
        self.assertEqual('CANCELED', self.job.status)
        self.assertEqual(self.old_time, self.job.finished_at)
        self.assertEqual(self.old_time, self.job.updated_at)

    async def test_cancel_response_uses_committed_mysql_timestamp_precision(self):
        async def mysql_commit():
            # MySQL DATETIME without fractional precision truncates the committed value.
            self.job.updated_at = self.job.updated_at.replace(microsecond=0)
            self.job.finished_at = self.job.finished_at.replace(microsecond=0)
        self.session.commit.side_effect = mysql_commit
        first = await self.manager.cancel_job('U0001', 'job')
        persisted = await self.manager.get_job('U0001', 'job')
        second = await self.manager.cancel_job('U0001', 'job')
        self.assertEqual(persisted, first)
        self.assertEqual(persisted, second)


class DirectSkillManifestTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_direct_skill_finalizes_its_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / 'output_20261208_213015_123456'
            with patch.object(rn, 'find_netconvert', return_value=Path(sys.executable)), \
                 patch.object(rn, 'run_process', AsyncMock(side_effect=RuntimeError('binary failed'))):
                with self.assertRaisesRegex(RuntimeError, 'binary failed'):
                    await rn.generate_real_network(RealNetworkParameters(area_mode='bbox', bbox=[0,0,.01,.01]),
                        directory, '', '', 1, 'test', 'test')
            manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual('FAILED', manifest['status'])
            self.assertIn('binary failed', manifest['error'])

    async def test_canceled_direct_skill_finalizes_its_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / 'output_20261208_213015_123456'
            entered = asyncio.Event()
            async def progress(stage):
                entered.set()
                await asyncio.Event().wait()
            with patch.object(rn, 'find_netconvert', return_value=Path(sys.executable)), \
                 patch.object(rn, 'run_process', AsyncMock(return_value='SUMO')):
                task = asyncio.create_task(rn.generate_real_network(RealNetworkParameters(area_mode='bbox', bbox=[0,0,.01,.01]),
                    directory, '', '', 1, 'test', 'test', progress))
                await asyncio.wait_for(entered.wait(), 3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual('CANCELED', json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))['status'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
