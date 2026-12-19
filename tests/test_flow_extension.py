"""A second configured Flow and Skill work without editing the generic engine."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from pydantic import BaseModel
from structured_fakes import StructuredFakeListChatModel as FakeListChatModel
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.engine.builder import build_dialogue_engine, FLOW_CONFIG_DIR
from backend.domain.messages import UserMessage, MessageType, BotMessage
from backend.domain.state import DialogueState
from backend.task.action.base import Action, ActionResult
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.registry import SkillRegistry, SkillSpec
from backend.skill_runtime.runtime import SkillRuntime
from backend.plan.planner import PlanSchemaError


class EchoAction(Action):
    name = 'action_echo_custom'

    async def run(self, state, action_kwargs):
        value = state.active_task.slots['amount']
        return ActionResult(slot_updates={'doubled': value * 2})


class ExtensionTests(unittest.IsolatedAsyncioTestCase):
    async def test_second_flow_custom_action_slot_and_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'extra.yml'
            path.write_text(yaml.safe_dump({'slots': {'amount': {'type': 'number'}}, 'flows': {
                'custom_flow': {'name': '测试流程', 'description': '测试第二个流程', 'input_slots': ['amount'],
                    'output_slots': ['doubled'], 'steps': [
                        {'id': 'start', 'type': 'start', 'next': 'collect'},
                        {'id': 'collect', 'type': 'collect', 'slot_name': 'amount', 'response': {'text': '请输入数量'}, 'next': 'execute'},
                        {'id': 'execute', 'type': 'action', 'action': 'action_echo_custom', 'next': 'reply'},
                        {'id': 'reply', 'type': 'action', 'action': 'action_response', 'args': {'text': '结果 {{ slots.doubled }}'}, 'next': 'end'},
                        {'id': 'end', 'type': 'end', 'next': []}]}}}), encoding='utf-8')
            model = FakeListChatModel(responses=[json.dumps({'task': {'commands': [
                {'command': 'start_flow', 'flow': 'custom_flow'},
                {'command': 'set_slots', 'slots': {'amount': 0}}]}})])
            engine = build_dialogue_engine(llm=model, extra_actions=[EchoAction()],
                flow_files=[FLOW_CONFIG_DIR/'system_flows.yml', path])
            state = DialogueState('extension')
            result = await engine.handle_dialogue(state, UserMessage('extension', 'one', MessageType.TEXT, text='数量0'))
            self.assertIn('结果 0', [msg.text for msg in result.messages])
            self.assertIsNone(state.active_task)
            inputs = engine.turn_planner._build_inputs_prompt
            state.start_session(); state.begin_turn(UserMessage('extension', 'two', MessageType.TEXT, text='测试'))
            available = json.loads(inputs(state, engine.task_handler.flows)['available_flows_json'])
            self.assertIn('custom_flow', [item['id'] for item in available['flows']])

    async def test_registered_second_skill_uses_its_own_contract(self):
        class EchoParameters(BaseModel):
            amount: int
        async def execute(parameters, output_dir, runtime, version, progress):
            return SkillResult({}, {'amount': parameters.amount, 'version': version})
        registry = SkillRegistry()
        registry.register(SkillSpec('echo-skill', '2.0', 'builtin:echo', EchoParameters, execute))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)/'echo-skill'; folder.mkdir()
            (folder/'SKILL.md').write_text('---\nname: echo-skill\ndescription: test\nmetadata:\n  version: "2.0"\n---\n', encoding='utf-8')
            result = await SkillRuntime(Path(directory), registry=registry).invoke('echo-skill', {'amount': 7}, folder/'output')
            self.assertEqual(7, result.metadata['amount'])
            with self.assertRaises(ValueError):
                registry.register(SkillSpec('echo-skill', '2.0', 'builtin:echo', EchoParameters, execute))

    async def test_nested_or_extra_task_fields_retry_before_execute(self):
        bad = [
            {'task': {'commands': [{'command': 'set_slots', 'slots': {'bbox': [116.4,39.9,116.5,40.0]}}], 'knowledge': None, 'chitchat': None}},
            {'task': {'commands': [{'command': 'set_slots', 'slots': {'bbox': [116.4,39.9,116.5,40.0]}}], 'flow_id': 'real_network_generation'}},
        ]
        start = {'task': {'commands': [{'command': 'start_flow', 'flow': 'real_network_generation'}]}}
        good = {'task': {'commands': [{'command': 'set_slots', 'slots': {'area_mode': 'bbox', 'bbox': [116.4,39.9,116.5,40.0]}}]}, 'chitchat': None}
        for invalid in bad:
            model = FakeListChatModel(responses=[json.dumps(start), json.dumps(invalid), json.dumps(good)])
            engine = build_dialogue_engine(llm=model)
            state = DialogueState('retry')
            await engine.handle_dialogue(state, UserMessage('retry','a',MessageType.TEXT,text='下载路网'))
            result = await engine.handle_dialogue(state, UserMessage('retry','b',MessageType.TEXT,text='bbox=[116.4,39.9,116.5,40.0]'))
            self.assertEqual('confirm', state.active_task.step_id)
            self.assertIn('请确认', result.messages[-1].text)
            self.assertEqual([116.4,39.9,116.5,40.0], state.active_task.slots['bbox'])
            self.assertNotIn('user_confirmation', state.active_task.slots)
