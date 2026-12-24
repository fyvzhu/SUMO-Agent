import asyncio
from uuid import uuid4
from test_demand_binding_api import WorkspaceApiCase
from mylight_service import service


class ExperimentJobs(WorkspaceApiCase):
    async def submit(self):
        net, _ = await self.grid(3)
        demand = await self.demand(net,12)
        data = dict(network_type='experiment',network_id=net,demand_id=demand,
                    strategies=['fixed_time','custom_rl'],end=180)
        return await self.manager.submit_network('alice',data,uuid4().hex,session_id=self.sid)

    async def test_session_owned_reports(self):
        from unittest.mock import patch
        from mylight_service import draft
        with service(), patch('backend.agent.signal_report.generate',return_value=draft()):
            job = await self.submit()
            await self.manager._tasks[job['id']]
        result = await self.manager.get_job('alice',job['id'],session_id=self.sid)
        self.assertEqual(result['status'],'SUCCESS',result.get('error'))
        key = job['network_id']
        record = await self.manager.get_network('alice',key,session_id=self.sid)
        self.assertEqual(record['metadata']['experiment']['labels']['custom_rl'],'自研模型')
        for role in ['report_pdf','cfg_custom_rl','tls_custom_rl']:
            self.assertTrue(await self.manager.artifact('alice',key,role,session_id=self.sid))
            self.assertIsNone(await self.manager.artifact('alice',key,role,session_id='other'))
            self.assertIsNone(await self.manager.artifact('bob',key,role,session_id=self.sid))
        self.assertEqual(len(await self.manager.list_networks('alice',session_id=self.sid)),1)

    async def test_job_progress_and_cancellation(self):
        with service('wait') as server:
            job = await self.submit()
            for i in range(100):
                view = await self.manager.get_job('alice',job['id'],session_id=self.sid)
                if view.get('evaluation',{}).get('completed'):
                    break
                await asyncio.sleep(.05)
            self.assertEqual(view['evaluation']['total'],20)
            self.assertEqual(view['evaluation']['counts']['custom_rl'],1)
            self.assertIsNone(await self.manager.get_job('alice',job['id'],session_id='other'))
            task = self.manager._tasks[job['id']]
            await self.manager.cancel_job('alice',job['id'],session_id=self.sid)
            await asyncio.gather(task,return_exceptions=True)
            self.assertEqual(server.deleted,'/v1/evaluations/eval_1')
