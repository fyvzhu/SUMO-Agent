"""Cross-feature dialogue regression using the production executor and fixture planner."""

import unittest
from types import SimpleNamespace
from uuid import uuid4
from backend.domain.messages import UserMessage, MessageType, FocusedObject
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from test_output_guidance import Manager, Planner


class Catalog(Manager):
    def __init__(self):
        super().__init__()
        self.ids = ['a', 'b']

    async def list_networks(self, owner, session_id=None):
        return [dict(id=i, filename=i + '.net.xml', parameters={}, type='network') for i in self.ids]

    async def get_network(self, owner_id, network_id, session_id=None):
        return next((r for r in await self.list_networks(owner_id) if r['id'] == network_id), None)

    async def matching_networks(self, owner, reference, session_id=None):
        return [r for r in await self.list_networks(owner) if r['id'] == reference]

    async def source_catalog(self, owner, network_id):
        return SimpleNamespace(source_sha256='a' * 64, path='example.net.xml', edges={}, lanes={})

    async def traffic_input_files(self, *args):
        return {}

    async def query_network(self, owner, network_id, parameters, session_id=None):
        self.calls.append((network_id, parameters['other_network_id']))
        return {'diff': 'ok'}


class Interactions(unittest.IsolatedAsyncioTestCase):
    def setup_flow(self, *turns):
        self.state = DialogueState('demo')
        self.manager = Catalog()
        self.engine = build_dialogue_engine(job_manager=self.manager, planner=Planner(turns))

    async def turn(self, text='开始', net=None):
        message = UserMessage('demo', uuid4().hex, MessageType.TEXT, text=text)
        if net:
            message = UserMessage(
                'demo', uuid4().hex, MessageType.OBJECT, object=FocusedObject(id=net, type='network')
            )
        return (await self.engine.handle_dialogue(self.state, message)).messages[-1]

    async def test_menu_sidebar_and_level(self):
        self.setup_flow(('traffic_generation', {'method': 'random'}))
        self.assertIn('选择', (await self.turn()).text)
        self.assertIn('车流程度', (await self.turn(net='a')).text)
        await self.turn(net='b')
        self.assertIn('b.net.xml', (await self.turn('重')).text)

    async def test_explicit_upload_overrides_single_auto_selection(self):
        self.setup_flow(
            (
                'network_edit',
                {'upload_role': 'source_network', 'edit_operation': 'set_speed', 'speed_kmh': 30},
            )
        )
        self.manager.ids = ['a']
        self.assertEqual('.net.xml', (await self.turn()).upload['accept'])
        self.assertIn('Edge', (await self.turn(net='a')).text)
        self.assertEqual('source_network', (await self.turn('更换路网')).upload['role'])

    async def test_traffic_replace_network_requires_new_confirmation(self):
        self.setup_flow(
            ('traffic_generation', {'method': 'random', 'traffic_level': 'heavy', 'network_id': 'a'})
        )
        first = await self.turn('使用路网 a')
        self.assertEqual('source_network', (await self.turn('上传路网')).upload['role'])
        updated = await self.turn(net='b')
        self.assertIn('b.net.xml', updated.text)
        self.assertNotEqual(first.interaction['id'], updated.interaction['id'])

    async def test_uploaded_route_pool_has_same_role_as_sidebar_demand(self):
        from backend.service.resource_service import input_kind

        self.assertEqual('demand', input_kind({'role': 'route_pool'}))
        self.assertEqual('turns', input_kind({'role': 'turns'}))

    async def test_second_role(self):
        self.setup_flow(('network_query', {'query_action': 'compare', 'network_id': 'a'}))
        self.assertTrue((await self.turn('对比路网 a')).upload)
        await self.turn(net='b')
        self.assertEqual([('a', 'b')], self.manager.calls)

    async def test_edit_continues(self):
        self.setup_flow(('network_edit', {'edit_operation': 'set_speed', 'speed_kmh': 32}))
        await self.turn()
        self.assertIn('Edge', (await self.turn(net='a')).text)

    async def test_method_change_forgets_zones(self):
        self.setup_flow(
            ('traffic_generation', {'network_id': 'a', 'method': 'taz_od', 'inputs': {'zones': 'example'}}),
            (None, {'method': 'random', 'traffic_level': 'light'}),
        )
        await self.turn('路网 a 分区 example')
        self.assertNotIn('交通分区', (await self.turn('改随机')).text)

    async def test_confirm_only_and_reset(self):
        self.setup_flow(
            ('real_network_generation', dict(nx=3, ny=3, road_length_m=100, lanes=1, output_dir='chosen'))
        )
        result = await self.turn()
        self.assertEqual('confirm', result.interaction['kind'])
        self.assertIn('自动创建', (await self.turn('使用默认目录')).text)
        self.assertFalse(self.manager.calls)

    async def test_job_pending_is_not_a_missing_network(self):
        self.setup_flow(
            ('traffic_generation', dict(method='random', traffic_level='light')),
            ('real_network_generation', dict(nx=3, ny=3, road_length_m=100, lanes=1)),
        )
        self.manager.ids = []
        self.assertTrue((await self.turn()).upload)
        await self.turn('先生成路网')
        msg = await self.turn('确认')
        self.assertIn('等待', msg.text)
        self.assertEqual('job', self.state.active_task.interaction['kind'])

    async def test_menu_not_exposed_to_prompt(self):
        from backend.plan.planner import TurnPlanner

        self.setup_flow(('traffic_generation', {'method': 'random'}))
        await self.turn()
        self.state.begin_turn(UserMessage('demo', 'next', MessageType.TEXT, text='选择第一个'))
        data = TurnPlanner()._build_inputs_prompt(self.state, self.engine.task_handler.flows)
        self.assertNotIn('_choices', data['active_task_json'])
        self.assertNotIn('new_edge_json', data['available_flows_json'])

    async def test_same_flow_independent_tasks_resume_by_instance(self):
        from backend.plan.turn_plan import TurnPlan

        self.setup_flow(('real_network_generation', {'nx': 3}))
        await self.turn()
        original = self.state.active_task.task_id

        class Commands:
            def __init__(self, commands):
                self.commands = commands

            async def predict(self, *a, **kw):
                return TurnPlan.from_dict({'task': {'commands': self.commands}, 'chitchat': None})

        self.engine.turn_planner = Commands(
            [
                dict(command='start_flow', flow='real_network_generation', new_task=True),
                dict(command='set_slots', slots={'nx': 7}),
            ]
        )
        await self.turn('先新建一个别的路网')
        self.assertNotEqual(original, self.state.active_task.task_id)
        second = self.state.active_task.task_id
        self.engine.turn_planner = Commands([dict(command='resume_flow', task_id=original)])
        await self.turn('恢复第一个')
        self.assertEqual(original, self.state.active_task.task_id)
        self.assertEqual(3, self.state.active_task.slots['nx'])
        self.assertEqual(second, self.state.paused_tasks[-1].task_id)
        self.assertEqual(7, self.state.paused_tasks[-1].slots['nx'])

    async def test_new_resource_flow_works_with_no_policy_or_engine_change(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from backend.engine.builder import FLOW_CONFIG_DIR

        with TemporaryDirectory() as root:
            p = Path(root) / 'flow.yml'
            p.write_text(
                """
slots:
  sample: {type: text, read_only: true}
flows:
  inspect_sample:
    name: 样本分析
    resources: {sample: network}
    steps:
      - {id: start, type: start, next: collect}
      - {id: collect, type: collect, slot_name: sample, resource_role: sample, response: {text: 请选择路网}, next: echo}
      - {id: echo, type: action, action: action_response, args: {text: "{{ slots.sample }}"}, next: end}
      - {id: end, type: end, next: []}
""",
                encoding='utf8',
            )
            self.state = DialogueState('demo')
            self.engine = build_dialogue_engine(
                job_manager=Catalog(),
                planner=Planner([('inspect_sample', {})]),
                flow_files=[FLOW_CONFIG_DIR / 'system_flows.yml', p],
            )
            self.assertEqual('.net.xml', (await self.turn()).upload['accept'])
            self.assertEqual('b', (await self.turn(net='b')).text)
            self.assertIsNone(self.state.active_task)
