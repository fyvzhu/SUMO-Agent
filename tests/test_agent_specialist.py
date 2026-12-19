"""M strategy regression tests. No database, files or live model required."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.domain.contexts import TaskContext
from backend.domain.messages import MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import FLOW_CONFIG_DIR, FLOW_CONFIG_FILES
from backend.plan.agent import TaskAgent
from backend.plan.context_builder import facts
from backend.plan.planner import TurnPlanner
from backend.plan.specialist import review_plan, risk
from backend.plan.turn_plan import TurnPlan
from backend.task.flow.loader import FlowLoader
from structured_fakes import StructuredFakeListChatModel


def case(text='将路网中 A0A1 的车道数改为3。', flow='network_edit', slots=None):
    flows = FlowLoader().load_many([FLOW_CONFIG_DIR / name for name in FLOW_CONFIG_FILES])
    state = DialogueState(user_id='alice')
    state.start_session()
    state.begin_turn(UserMessage('alice', 'message-1', MessageType.TEXT, text=text))
    plan = TurnPlan.from_dict({'task': {'commands': [
        {'command': 'start_flow', 'flow': flow},
        {'command': 'set_slots', 'slots': slots or {
            'edit_operation': 'set_lane_count', 'edge_ids': ['A0A1'], 'num_lanes': 2}},
    ]}})
    return state, flows, plan


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.planner = TurnPlanner()
        self.planner._structured = AsyncMock()

    def propose(self, changes, clear=()):
        def resolve(inputs, schema, prompt, *, attempts):
            self.assertEqual(attempts, 1)
            return schema.model_validate({'accept': False, 'corrections': changes, 'clear': list(clear)})
        self.planner._structured.side_effect = resolve

    async def test_correct_lane_count_and_preserve_target(self):
        self.propose({'num_lanes': 3})
        result = await review_plan(self.planner, *case())
        self.assertEqual(result.task.commands[-1].slots, {
            'edit_operation': 'set_lane_count', 'edge_ids': ['A0A1'], 'num_lanes': 3})
        self.planner._structured.assert_awaited_once()

    async def test_typed_reviewer_is_wired_into_prediction_without_mutating_state(self):
        state, flows, original = case()
        llm = StructuredFakeListChatModel(
            responses=[json.dumps({'task': {'commands': [
                {'command': 'start_flow', 'flow': 'network_edit'},
                {'command': 'set_slots', 'slots': original.task.commands[-1].slots},
            ]}})],
            role_responses={'SpecialistReview': [
                {'accept': False, 'corrections': {'num_lanes': 3}, 'clear': []}
            ]})
        plan = await TurnPlanner(llm=llm).predict(state, flows=flows)
        self.assertEqual(plan.task.commands[-1].slots['num_lanes'], 3)
        self.assertEqual(llm.role_responses['SpecialistReview'], [])
        self.assertIsNone(state.active_task)

    def test_catalog_covers_all_configured_operations_and_only_declared_fields(self):
        from backend.plan.contracts import SELECTOR, operations
        from backend.plan.schema import slot_schema
        from backend.skill_runtime.traffic_models import REQUIRED_ROLES
        _, flows, _ = case()
        generation = {'real_network_generation': ('real', 'simplified'), 'traffic_generation': REQUIRED_ROLES}
        for flow_id, key in SELECTOR.items():
            with self.subTest(flow=flow_id):
                slots = {slot.name: slot for slot in flows.get_flow_by_id(flow_id).slots}
                catalog = operations(flow_id)
                self.assertEqual(set(generation.get(flow_id, slots[key].choices)), set(catalog))
                fields = slot_schema(flows, flow_id).model_fields
                for spec in catalog.values():
                    if isinstance(spec, dict):
                        self.assertFalse(set(spec.get('fields', ())) - fields.keys())

    async def test_unavailable_or_unsafe_proposals_keep_draft(self):
        inputs = case()
        self.planner._structured.side_effect = TimeoutError()
        self.assertIs(await review_plan(self.planner, *inputs), inputs[-1])
        for changes in ({'network_id': 'other'}, {'output_dir': 'other'},
                        {'scope_all': True}, {'num_lanes': 9}, {'num_lanes': '3'}):
            with self.subTest(changes=changes):
                self.propose(changes)
                self.assertIs(await review_plan(self.planner, *inputs), inputs[-1])

    async def test_simple_query_no_review(self):
        inputs = case('查询车流总数', 'traffic_query', {'traffic_query_action': 'vehicle_total'})
        self.assertIs(await review_plan(self.planner, *inputs), inputs[-1])
        self.planner._structured.assert_not_awaited()

    async def test_general_request_cannot_guess_action(self):
        inputs = case('我想查询车流', 'traffic_query', {'traffic_query_action': 'vehicle_total'})
        result = await review_plan(self.planner, *inputs)
        self.assertEqual(len(result.task.commands), 1)
        self.planner._structured.assert_not_awaited()

    async def test_file_risk_on_first_turn_exposes_only_names(self):
        inputs = case(r'查询车流总数 "D:\private\a.net.xml" "D:\private\b.rou.xml" "D:\private\c.csv"',
                      'traffic_query', {'traffic_query_action': 'vehicle_total'})
        self.planner._structured.return_value = SimpleNamespace(accept=True)
        self.assertIs(await review_plan(self.planner, *inputs), inputs[-1])
        self.planner._structured.assert_awaited_once()
        payload = self.planner._structured.await_args.args[0]['user_message']
        self.assertIn('a.net.xml', payload)
        self.assertNotIn('private', payload)

    async def test_repeated_question_review_cannot_ask_known_field(self):
        self.planner.decide = AsyncMock(return_value=SimpleNamespace(slot='vehicle_count', question='增加几辆？'))
        request = {}
        question = '需要增加哪种车型？'
        await TaskAgent(self.planner, None)._clarify(request, SimpleNamespace(slot='vehicle_class', question=question),
            {'missing': {'vehicle_class': '请提供车型。'}, 'flow': 'traffic_edit', 'previous_question': question})
        self.planner.decide.assert_awaited_once()
        self.assertEqual(request['slot'], 'vehicle_class')

    def test_task_evidence_round_trip(self):
        task = TaskContext('traffic_edit', objective='增加30辆\n更正为20辆公交车', last_question='增加几辆？',
                           resources={'traffic': {'filename': 'demo.rou.xml'}}, interaction={'slot': 'vehicle_count'})
        restored = TaskContext.from_dict(task.to_dict())
        self.assertEqual(restored.last_question, task.last_question)
        evidence = facts(restored)
        self.assertEqual(evidence['statements'][-1]['quantities'], ['20辆'])
        self.assertEqual(evidence['resources'], {'traffic': 'demo.rou.xml'})
        self.assertEqual(evidence['pending'], 'vehicle_count')

    def test_switch_files_and_map_trigger_review(self):
        self.assertTrue(risk('traffic_generation', {'method': 'random'}, {'method': 'geo_od'}, '', 0))
        self.assertTrue(risk('traffic_generation', {}, {}, '', 3))
        self.assertTrue(risk('network_query', {}, {'query_action': 'summary'}, '绘制底图', 0))

    async def test_early_finish_recovers_missing_field(self):
        self.planner.decide = AsyncMock(return_value=SimpleNamespace(slot='num_lanes', question='车道数是多少（正整数）？'))
        request = {}
        await TaskAgent(self.planner, None)._clarify(request, SimpleNamespace(slot=None, question=None),
            {'missing': {'num_lanes': '请提供车道数（正整数）。'}, 'flow': 'network_edit', 'previous_question': ''})
        self.assertEqual(request['slot'], 'num_lanes')
        self.assertEqual(request['text'], '车道数是多少（正整数）？')
        self.planner.decide.assert_awaited_once()
