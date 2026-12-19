import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import OutputParserException
from structured_fakes import StructuredFakeListChatModel as FakeListChatModel
from backend.domain.messages import MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import FLOW_CONFIG_DIR, FLOW_CONFIG_FILES
from backend.plan.planner import TurnPlanner, PlanSchemaError
from backend.plan.turn_validator import TurnPlanValidator
from backend.task.command.models import SetSlotsCommand, StartFlowCommand
from backend.task.flow.loader import FlowLoader
from backend.plan.schema import build_decision_schema
from backend.prompts.loader import load_prompt


class PromptRecorder(BaseCallbackHandler):
    def __init__(self):
        self.prompts = []

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.prompts.extend(message.content for batch in messages for message in batch)


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    async def test_slot_only_new_request_must_be_replanned_before_execution(self):
        update = {'command':'set_slots','slots':{'method':'geo_od'}}
        responses=[json.dumps({'task':{'commands':commands}}) for commands in
                   ([update],[{'command':'start_flow','flow':'traffic_generation'},update])]
        plan=await TurnPlanner(llm=FakeListChatModel(responses=responses)).predict(self.state,flows=self.flows)
        self.assertEqual('traffic_generation',plan.task.commands[0].flow)
        self.assertEqual('geo_od',plan.task.commands[1].slots['method'])

    async def test_schema_retry_contains_field_feedback_without_user_payload(self):
        recorder=PromptRecorder()
        invalid=json.dumps({'task':{'commands':[{'command':'start_flow','flow':'network_edit'},
            {'command':'set_slots','slots':{'edge_ids':'not-a-list'}}]},'chitchat':None})
        valid=json.dumps({'task':{'commands':[{'command':'start_flow','flow':'network_edit'},
            {'command':'set_slots','slots':{'edge_ids':['A0B0'],'edit_operation':'delete_edges'}}]},'chitchat':None})
        planner=TurnPlanner(llm=FakeListChatModel(responses=[invalid,valid],callbacks=[recorder]))
        plan=await planner.predict(self.state,flows=self.flows)
        self.assertEqual('network_edit',plan.task.commands[0].flow)
        feedback=[text for text in recorder.prompts if '校验提示' in str(text)]
        self.assertTrue(feedback)
        self.assertIn('edge_ids',str(feedback))
        self.assertNotIn('not-a-list',str(feedback))
    def setUp(self):
        self.flows = FlowLoader().load_many([FLOW_CONFIG_DIR / name for name in FLOW_CONFIG_FILES])
        self.state = DialogueState(user_id='alice')
        self.state.start_session()
        self.state.begin_turn(UserMessage('alice', 'message-1', MessageType.TEXT, text='生成坐标0,0半径1公里路网'))

    async def predict(self, response, **kwargs):
        return await TurnPlanner(llm=FakeListChatModel(responses=[response], **kwargs)).predict(
            self.state, flows=self.flows)

    def test_prompt_task_and_chitchat_examples_match_actual_tool_schema(self):
        examples = re.findall(r'```json\s*(.*?)\s*```', load_prompt('turn_plan'), flags=re.DOTALL)
        self.assertGreaterEqual(len(examples), 2, 'Task and Chitchat structure examples must remain explicit')
        schema = build_decision_schema(self.flows)
        routes = [schema.model_validate(json.loads(example)).routes for example in examples]
        self.assertIn(['task'], routes)
        self.assertIn(['chitchat'], routes)

    async def test_real_chain_parses_json_commands_and_preserves_zero(self):
        payload = {'task': {'commands': [
            {'command': 'start_flow', 'flow': 'real_network_generation'},
            {'command': 'set_slots', 'slots': {'area_mode': 'coordinate_radius', 'center_lon': 0,
                                             'center_lat': 0, 'radius_km': 1}}]}}
        for response in [json.dumps(payload), '```json\n' + json.dumps(payload) + '\n```']:
            with self.subTest(response=response):
                plan = await self.predict(response)
                self.assertIsInstance(plan.task.commands[0], StartFlowCommand)
                self.assertIsInstance(plan.task.commands[1], SetSlotsCommand)
                self.assertEqual(payload['task']['commands'][1]['slots'], plan.task.commands[1].slots)
                self.assertIsNone(plan.chitchat)
                self.assertTrue(TurnPlanValidator().validate(
                    self.state, plan, flow_list=self.flows).valid)

    async def test_real_chain_rejects_removed_track_and_parses_chitchat(self):
        with self.assertRaises(PlanSchemaError):
            await self.predict('{"knowledge": {"intents": ["network_knowledge"]}}')
        plan = await self.predict('{"chitchat": {}}')
        self.assertIsNotNone(plan.chitchat)
        self.assertIsNone(plan.task)

    async def test_json_parse_and_contract_exceptions_propagate(self):
        with self.assertRaises(PlanSchemaError):
            await self.predict('this is not JSON')
        invalid = ['[]', '{"unknown": true}', '{"task": {"commands": "bad"}}',
                   '{"knowledge": {"intents": [1]}}', '{"chitchat": {"text": "hello"}}',
                   '{"task": {"commands": [{"command": "invented"}]}}']
        for response in invalid:
            with self.subTest(response=response), self.assertRaises(ValueError):
                await self.predict(response)

    async def test_model_failure_and_missing_configuration_propagate(self):
        def fail_model(*args, **kwargs):
            raise ConnectionError('fake transport failure')
        with patch.object(FakeListChatModel, '_call', side_effect=fail_model):
            with self.assertRaisesRegex(ConnectionError, 'fake transport failure'):
                await self.predict('{"chitchat": {}}')
        with patch('backend.plan.planner.get_llm', side_effect=ValueError('missing key')):
            with self.assertRaisesRegex(RuntimeError, 'LLM configuration'):
                await TurnPlanner().predict(self.state, flows=self.flows)

    async def test_prompt_exposes_business_flows_only_without_graph_steps(self):
        recorder = PromptRecorder()
        planner = TurnPlanner(llm=FakeListChatModel(responses=['{"chitchat": {}}'], callbacks=[recorder]))
        inputs = planner._build_inputs_prompt(self.state, self.flows)
        available = json.loads(inputs['available_flows_json'])['flows']
        self.assertEqual({'real_network_generation','network_query','network_edit','traffic_generation','traffic_query','traffic_edit'}, {flow['id'] for flow in available})
        self.assertTrue(all('steps' not in flow for flow in available))
        self.assertTrue(all(not flow['id'].startswith('system_') for flow in available))
        network = next(flow for flow in available if flow['id'] == 'real_network_generation')
        self.assertIn('bbox', {slot['name'] for slot in network['slots']})
        await planner.predict(self.state, flows=self.flows)
        self.assertEqual(2, len(recorder.prompts))
        prompt = '\n'.join(recorder.prompts)
        self.assertIn('real_network_generation', prompt)
        self.assertIn('生成坐标0,0半径1公里路网', prompt)
        for flow in self.flows.flows:
            if flow.id.startswith('system_'):
                self.assertNotIn(flow.id, prompt)
