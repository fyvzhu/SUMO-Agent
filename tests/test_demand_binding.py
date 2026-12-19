"""Check paired source selection without a database or business workspace."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.config.config import settings
from backend.domain.contexts import TaskContext
from backend.domain.messages import FocusedObject
from backend.domain.state import DialogueState
from backend.service.resource_service import bind, resolve_object
from backend.service.upload_service import register_files
from backend.task.flow.uploads import upload_control
from backend.uploads.store import UploadStore


ROU = b'<routes><vehicle id="v" depart="0"><route edges="e1 e2"/></vehicle></routes>'
NET = b'<net/>'


class PairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = DialogueState('alice')
        self.sid = self.state.new_session().session_id
        self.task = self.state.active_task = TaskContext('traffic_edit', 'prepare', {'factor': 2})
        self.store = UploadStore(self.root / 'uploads')
        self.generated = {}
        self.manager = SimpleNamespace(
            upload_store=self.store,
            list_networks=self.networks,
            list_traffic=self.demands,
            get_network=self.get,
            artifact=self.artifact,
            import_network=self.import_network,
        )
        self.control = dict(resource_type='demand_pair', role='source_network')
        self.flow = SimpleNamespace(resources={'source_network': 'network', 'source_demand': 'demand'})
        policy = SimpleNamespace(apply_updates=lambda state, flow, changes, *_: state.active_task.slots.update(changes))
        self.engine = SimpleNamespace(
            job_manager=self.manager,
            task_handler=SimpleNamespace(
                flows=SimpleNamespace(get_flow_by_id=lambda _: self.flow),
                processor=SimpleNamespace(policies=SimpleNamespace(get=lambda _: policy)),
            ),
        )

    async def networks(self, owner, session_id):
        return [r for r in self.generated.values() if r['type']=='network' and await self.get(owner,r['id'],session_id)]

    async def demands(self, owner, session_id):
        return [r for r in self.generated.values() if r['type']=='demand' and await self.get(owner,r['id'],session_id)]

    async def get(self, owner_id, network_id, session_id):
        if owner_id == 'alice' and session_id == self.sid:
            return self.generated.get(network_id)

    async def artifact(self, owner, identifier, kind, session_id):
        if row := await self.get(owner, identifier, session_id):
            return self.root / row['filename']

    async def import_network(self, owner, session_id, data, name, **kwargs):
        self.assertEqual(('alice', self.sid, NET), (owner, session_id, data))
        row = self.make(name)
        row['parameters']['network_type'] = 'uploaded'
        return row

    def make(self, name, parent=None):
        kind = 'demand' if parent else 'network'
        params = {'network_type':'traffic', 'parent_network_id':parent} if parent else {'network_type':'simplified'}
        row = dict(id='id_'+name, type=kind, name=name, filename=name, parameters=params, session_id=self.sid)
        self.generated[row['id']] = row
        (self.root / name).write_bytes(ROU if parent else NET)
        return row

    def test_format_and_role_restrictions(self):
        for data, name in [
            (NET, 'x.rou.xml'),
            (ROU, 'x.csv'),
            (b'<routes><include href="path"/></routes>', 'x.rou.xml'),
            (b'<!DOCTYPE routes><routes/>', 'x.rou.xml'),
            (b'<routes><route id="r" edges="e1 e2"/></routes>', 'x.rou.xml'),
        ]:
            with self.subTest(name=name, content=data), self.assertRaises(ValueError):
                self.store.create_input('alice', self.sid, 'task', 'source_demand', data, name)
        pool = self.store.create_input('alice', self.sid, 'task', 'route_pool', ROU, 'pool.rou.xml')
        with self.assertRaises(ValueError):
            bind(self.engine, self.state, pool, 'demand', 'source_demand')
        self.assertNotIn('demand_id',self.task.slots)

    async def test_pair_upload_in_either_order_and_expired_interaction(self):
        from backend.service.demand_sources import hydrate_sources
        self.assertIsNotNone(await hydrate_sources(self.manager, self.state))
        self.assertIn('自动匹配', self.task.interaction['text'])
        self.assertEqual(['车流'],[f['label'] for f in self.task.interaction['files']])
        control = upload_control(self.state)
        self.assertTrue(control['multiple'])
        self.assertIn('.rou.xml',control['accept'])
        self.assertIn('.net.xml',control['accept'])
        for parts in [[(ROU,'one.rou.xml'), (NET,'one.net.xml')], [(NET,'one.net.xml'), (ROU,'one.rou.xml')]]:
            first, second = await register_files(self.manager, self.state, control, parts)
            self.assertEqual(('network','source_demand'), (first['type'],second['role']))
            for row, expected in ((first,'network'),(second,'demand')):
                obj = FocusedObject(row['id'],'upload',attributes={'task_id':control['task_id']})
                resolved, kind = await resolve_object(self.manager,self.state,obj)
                self.assertEqual((row['id'],expected), (resolved['id'], kind))
        self.task.interaction.clear()
        with self.assertRaises(ValueError):
            await resolve_object(self.manager,self.state,obj)
        with self.assertRaises(ValueError):
            await register_files(self.manager,self.state,control,[(ROU,'one.rou.xml'), (ROU,'two.rou.xml')])

    async def test_version_owner_role_and_session(self):
        from backend.service.demand_sources import resolve_source
        record = self.store.create_input('alice', self.sid, 'task', 'source_demand', ROU, 'x.rou.xml')
        ref = record['id']
        for user,sid,role in [('bob',self.sid,'source_demand'),('alice','other','source_demand'),('alice',self.sid,'source_network'),('alice',None,'source_demand')]:
            with self.assertRaises(ValueError):
                await resolve_source(self.manager,user,sid,role,ref)
        _, path, digest = await resolve_source(self.manager,'alice',self.sid,'source_demand',ref)
        self.assertEqual(hashlib.sha256(ROU).hexdigest(),digest)
        self.assertEqual(ROU,path.read_bytes())
        path.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            await resolve_source(self.manager,'alice',self.sid,'source_demand',ref)

    async def test_related_network_explicit_override_and_reuse(self):
        from backend.service.demand_sources import hydrate_sources, remember_sources, resolve_source
        a, b = self.make('one.net.xml'), self.make('two.net.xml')
        row = self.make('input.rou.xml', a['id'])
        row['metadata'] = {'source_sha256':'network_digest'}
        self.task.slots['demand_reference'] = row['filename']
        self.assertIsNone(await hydrate_sources(self.manager,self.state))
        self.assertEqual(a['id'],self.task.slots['network_id'])
        self.assertNotEqual('network_digest', self.task.resources['source_demand']['sha256'])
        self.assertEqual(hashlib.sha256(ROU).hexdigest(),
                         (await resolve_source(self.manager,'alice',self.sid,'source_demand',row['id']))[2])
        self.task.slots['network_reference'] = b['name']
        self.assertIsNone(await hydrate_sources(self.manager,self.state))
        self.assertEqual(b['id'],self.task.slots['network_id'])
        remember_sources(self.state)
        self.state.active_task = TaskContext('traffic_query','prepare')
        self.assertIsNotNone(await hydrate_sources(self.manager,self.state))
        self.assertFalse(self.state.active_task.resources)
        self.assertFalse(self.state.active_task.slots)
        self.state.new_session()
        self.state.active_task = TaskContext('traffic_query','prepare')
        self.assertIsNotNone(await hydrate_sources(self.manager,self.state))
        self.assertFalse(self.state.active_task.resources)

    async def test_ambiguous_name_and_single_replacement(self):
        from backend.service.demand_sources import hydrate_sources
        network = self.make('one.net.xml')
        self.task.slots.update(network_id=network['id'],demand_reference='duplicate.rou.xml')
        for i in range(2):
            self.store.create_input('alice',self.sid,'task','source_demand',ROU,'duplicate.rou.xml')
        self.assertIsNotNone(await hydrate_sources(self.manager,self.state))
        self.assertEqual(2,len(self.task.interaction['items']))
        self.assertNotIn('demand_id', self.task.slots)
        self.task.slots['upload_role'] = 'source_demand'
        self.assertIsNotNone(await hydrate_sources(self.manager,self.state,reason='道路不匹配'))
        self.assertIn('道路不匹配', self.task.interaction['text'])
        self.assertEqual('source_demand', self.task.interaction['role'])
        self.assertEqual(network['id'], self.task.slots['network_id'])
        self.assertEqual(2,self.task.slots['factor'])

    async def test_local_pair_snapshot_and_changed_original(self):
        from backend.service.demand_sources import resolve_source
        from backend.service.path_inputs import bind_paths, split_paths
        shared = self.root / 'shared'
        shared.mkdir()
        net = shared / 'one.net.xml'
        demand = shared / 'two 车流.rou.xml'
        net.write_bytes(NET)
        demand.write_bytes(ROU)
        files, _, _ = split_paths(f'使用 {demand} 和 {net}，调整车流')
        self.assertEqual([str(demand),str(net)],files)
        with patch.object(settings,'local_input_roots',str(shared)), patch(
            'backend.service.path_inputs.registered',new=AsyncMock(return_value=None)
        ):
            await bind_paths(self.engine,self.state,files)
            ref = self.task.slots['demand_id']
            _, path, _ = await resolve_source(self.manager,'alice',self.sid,'source_demand',ref)
            self.assertNotEqual(demand,path)
            self.assertEqual(ROU,path.read_bytes())
            demand.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                await resolve_source(self.manager,'alice',self.sid,'source_demand',ref)
