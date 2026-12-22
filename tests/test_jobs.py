import asyncio

from helpers import FakeRuntime, JobCase


class NetworkJobTests(JobCase):
    async def test_submit_idempotency_conflict_and_owner_isolation(self):
        first = await self.submit(session_id='session-a')
        duplicate = await self.submit(session_id='session-a')
        self.assertEqual(first["id"], duplicate["id"])
        with self.assertRaises(ValueError):
            await self.submit(parameters={"location": "different"}, session_id='session-a')
        other = await self.submit(owner="bob", session_id='session-a')
        self.assertNotEqual(first["id"], other["id"])
        self.assertIsNone(await self.manager.get_job("bob", first["id"]))
        bob_jobs = await self.manager.list_jobs("bob")
        self.assertEqual([other["id"]], [job["id"] for job in bob_jobs])
        self.assertNotIn(first["id"], [job["id"] for job in bob_jobs])
        await self.wait(first)
        bob_task = self.manager._tasks.get(other["id"])
        if bob_task:
            await asyncio.wait_for(asyncio.shield(bob_task), timeout=5)
        finished = await self.manager.get_job("bob", other["id"])
        self.assertEqual("SUCCESS", finished["status"])

    async def test_job_api_returns_authoritative_directory_without_chat_prose(self):
        job = await self.submit(session_id='session-a')
        finished = await self.wait(job)
        self.assertNotIn('notification',finished)
        self.assertTrue(finished['directory'])
        again = await self.manager.get_job('alice', job['id'], session_id='session-a')
        self.assertEqual(again['directory'], finished['directory'])

    async def test_success_validated_and_public_metadata(self):
        from backend.infrastructure.logging import logger
        records = []
        sink = logger.add(lambda m: records.append(m.record['message']), level='INFO')
        try:
            job = await self.submit(session_id='session-a')
            finished = await self.wait(job)
        finally:
            logger.remove(sink)
        final = [m for m in records if '[任务完成]' in m]
        self.assertEqual(len(final),1)
        self.assertIn('执行耗时',final[0])
        self.assertNotIn('执行耗时 -',final[0])
        self.assertNotIn('原因=-',final[0])
        self.assertEqual("SUCCESS", finished["status"])
        networks = await self.manager.list_networks("alice")
        self.assertEqual(1, len(networks))
        self.assertTrue(networks[0]["metadata"]["validated"])
        self.assertNotIn("netconvert_binary", networks[0]["metadata"])
        response = await self.api("GET", f"/api/networks/{job['network_id']}/artifacts/metadata")
        self.assertEqual(200, response.status_code)
        raw = response.json()
        self.assertNotIn("netconvert_binary", raw)
        self.assertNotIn("unknown", raw)

    async def test_stage_failure_is_logged_once_with_the_job_and_without_secret(self):
        from unittest.mock import AsyncMock
        from backend.infrastructure.logging import logger
        from backend.infrastructure.sumo.errors import NetworkStageError
        error = NetworkStageError('conversion', 'netconvert 退出码 1，连接无效 token=hidden-stage-secret')
        self.manager.skill_runtime.invoke = AsyncMock(side_effect=error)
        records = []
        sink = logger.add(lambda m: records.append(m.record), level='INFO')
        try:
            job = await self.wait(await self.submit(request='stage-logging', session_id='session-a'))
        finally:
            logger.remove(sink)
        self.assertEqual(job['status'], 'FAILED')
        failures = [r for r in records if r['level'].name == 'ERROR' and r['extra']['job_id'] == job['id']]
        self.assertEqual(len(failures), 1)
        self.assertIn('路网转换', failures[0]['message'])
        self.assertIn('退出码 1', failures[0]['message'])
        self.assertNotIn('hidden-stage-secret', failures[0]['message'] + failures[0]['extra']['stack'])
        self.assertEqual(failures[0]['extra']['session_id'], 'session-a')
        self.assertFalse(any(r['level'].name=='SUCCESS' and r['extra']['job_id']==job['id'] for r in records))

    async def test_failure_and_unvalidated_result(self):
        self.runtime.mode = "failure"
        failed = await self.wait(await self.submit(session_id='session-a'))
        self.assertEqual("FAILED", failed["status"])
        self.assertNotIn(str(self.root), failed["error"])
        await self.manager.close()
        self.runtime = FakeRuntime("unvalidated")
        self.manager = type(self.manager)(self.sessions, self.root / "workspace", self.runtime)
        await self.manager.start()
        unvalidated = await self.wait(await self.submit(request="unvalidated", session_id='session-a'))
        self.assertEqual("FAILED", unvalidated["status"])

    async def test_persisted_terminal_notifications_distinguish_failure_stages(self):
        from unittest.mock import AsyncMock
        from backend.infrastructure.sumo.errors import NetworkStageError
        for stage, phrase in [('download', '下载失败'), ('conversion', '转换失败'), ('validation', '校验')]:
            self.manager.skill_runtime.invoke = AsyncMock(side_effect=NetworkStageError(stage, 'private debug details'))
            job = await self.wait(await self.submit(request='failure-' + stage, session_id='session-a'))
            self.assertEqual('FAILED', job['status'])
            self.assertIn(phrase, job['diagnosis']['stage'])
            self.assertNotIn('private', job['diagnosis']['stage'])
            again = await self.manager.get_job('alice', job['id'])
            self.assertEqual(job['diagnosis']['stage'], again['diagnosis']['stage'])
        self.assertEqual([], await self.manager.list_networks('alice'))

    async def test_cancel_waits_until_worker_exits(self):
        self.runtime = FakeRuntime("hold")
        await self.manager.close()
        self.manager = type(self.manager)(self.sessions, self.root / "workspace", self.runtime)
        await self.manager.start()
        job = await self.submit(session_id='session-a')
        await asyncio.wait_for(self.runtime.started.wait(), 5)
        canceled = await self.manager.cancel_job("alice", job["id"])
        self.assertEqual("CANCELED", canceled["status"])
        self.assertTrue(self.runtime.exited.is_set())
        self.assertNotIn(job["id"], self.manager._tasks)

    async def test_restart_marks_incomplete_jobs_failed(self):
        job = await self.submit(session_id='session-a')
        await asyncio.wait_for(self.runtime.started.wait(), 5)
        await self.manager.close()
        from backend.persistence.models.job_record import JobRecord
        async with self.sessions() as session:
            row = await session.get(JobRecord, job["id"])
            row.status = "RUNNING"
            await session.commit()
        await self.manager.start()
        self.assertEqual("FAILED", (await self.manager.get_job("alice", job["id"]))["status"])

    async def test_artifact_path_traversal_is_rejected(self):
        job = await self.wait(await self.submit(session_id='session-a'))
        await self.set_artifacts(job["network_id"], {"network": "../../outside.xml"})
        self.assertIsNone(await self.manager.artifact("alice", job["network_id"], "network"))
        response = await self.api("GET", f"/api/networks/{job['network_id']}/artifacts/network")
        self.assertEqual(404, response.status_code)

    async def test_list_endpoints_return_envelopes_and_owner_whitespace_is_rejected(self):
        await self.wait(await self.submit(session_id='session-a'))
        self.assertEqual({"jobs": 1}, {"jobs": len((await self.api("GET", "/api/jobs")).json()["jobs"])})
        self.assertEqual(1, len((await self.api("GET", "/api/networks")).json()["networks"]))
        self.assertEqual(422, (await self.api("GET", "/api/jobs", owner="   ")).status_code)
