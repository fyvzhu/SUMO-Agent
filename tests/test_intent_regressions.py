import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from structured_fakes import StructuredFakeListChatModel as FakeListChatModel
from openai import APITimeoutError, AuthenticationError, RateLimitError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.domain.messages import MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.infrastructure.llm import get_llm, ModelConfigurationError
from backend.config.config import settings
from test_dialogue import ScriptedPlanner, FakeJobManager, task_plan


class IntentRegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.jobs = FakeJobManager()
        self.state = DialogueState('intent-regression')

    async def send(self, engine, text, mid):
        return await engine.handle_dialogue(self.state, UserMessage(
            self.state.user_id, mid, MessageType.TEXT, text=text))

    async def test_identity_runs_chitchat_model_not_faq_or_fallback(self):
        model = FakeListChatModel(responses=['{"task":null,"chitchat":{}}',
                                            '我是 SUMO Agent，可以帮助你下载真实路网。'])
        engine = build_dialogue_engine(self.jobs, llm=model)
        reply = await self.send(engine, '你是谁？', 'identity')
        self.assertIn('我是 SUMO Agent', reply.messages[0].text)
        self.assertIsNone(self.state.active_task)
        self.assertEqual([], self.jobs.requests)
        self.assertFalse(hasattr(engine, 'knowledge_handler'))

    async def test_download_flow_collects_then_chat_preserves_task(self):
        model = FakeListChatModel(responses=[
            '{"task":{"commands":[{"command":"start_flow","flow":"real_network_generation"},{"command":"set_slots","slots":{"network_type":"real"}}]}}',
            '{"chitchat":{}}', '我是 SUMO Agent。',
            '{"task":{"commands":[{"command":"set_slots","slots":{"area_mode":"coordinate_radius","center_lon":116.4,"center_lat":39.9}}]}}',
            '{"task":{"commands":[{"command":"set_slots","slots":{"radius_km":0.2}}]}}',
        ])
        engine = build_dialogue_engine(self.jobs, llm=model)
        first = await self.send(engine, '我想下载路网', 'download')
        self.assertIn('请选择真实路网获取方式', first.messages[-1].text)
        before = copy.deepcopy(self.state.active_task)
        identity = await self.send(engine, '你是谁？', 'identity')
        self.assertIn('SUMO Agent', identity.messages[0].text)
        self.assertEqual(before, self.state.active_task)
        await self.send(engine, '中心经纬度116.4,39.9，半径稍后提供', 'location')
        summary = await self.send(engine, '0.2公里', 'radius')
        self.assertIn('请确认', summary.messages[-1].text)
        canceled = await self.send(engine, '取消', 'cancel')
        self.assertIn('取消', canceled.messages[0].text)
        self.assertEqual([], self.jobs.requests)

    async def test_provider_errors_are_not_reported_as_invalid_json(self):
        request = httpx.Request('POST', 'https://example.invalid/chat')
        response = httpx.Response(401, request=request)
        cases = [(APITimeoutError(request=request), '超时'),
                 (ConnectionError('private provider payload'), '连接'),
                 (ModelConfigurationError('private key'), '配置'),
                 (AuthenticationError('private key', response=response, body=None), '认证'),
                 (RateLimitError('private payload', response=httpx.Response(429, request=request), body=None), '暂时不可用')]
        for index, (error, expected) in enumerate(cases):
            planner = ScriptedPlanner(); planner.plans.append(error)
            engine = build_dialogue_engine(self.jobs, planner=planner)
            reply = await self.send(engine, '我想下载路网', f'error-{index}')
            self.assertIn(expected, reply.messages[0].text)
            self.assertNotIn('无法解析', reply.messages[0].text)
            self.assertNotIn('private', reply.messages[0].text)
        self.assertEqual([], self.jobs.requests)

    async def test_bad_json_and_programming_error_are_distinct(self):
        engine = build_dialogue_engine(self.jobs, llm=FakeListChatModel(responses=['not json']))
        reply = await self.send(engine, '你是谁？', 'json')
        self.assertIn('格式连续校验失败', reply.messages[0].text)
        planner = ScriptedPlanner(); planner.plans.append(AttributeError('programming bug'))
        with self.assertRaises(AttributeError):
            await self.send(build_dialogue_engine(self.jobs, planner=planner), '你好', 'bug')

    async def test_chitchat_generation_timeout_is_caught_separately(self):
        planner = ScriptedPlanner(); planner.plans.append({'chitchat': {}})
        engine = build_dialogue_engine(self.jobs, planner=planner)
        async def failure(*args, **kwargs):
            raise TimeoutError('model response timeout')
        engine.chit_chat_handler.handle = failure
        reply = await self.send(engine, '你是谁？', 'chat-timeout')
        self.assertIn('超时', reply.messages[0].text)

    def test_qwen_disables_thinking_without_changing_other_providers(self):
        get_llm.cache_clear()
        self.addCleanup(get_llm.cache_clear)
        with patch.object(settings, 'llm_api_key', 'test-not-a-real-key'), patch.object(settings, 'llm_model', 'qwen3.5-plus'):
            with patch('backend.infrastructure.llm.init_chat_model') as factory:
                get_llm()
                self.assertEqual({'enable_thinking': False}, factory.call_args.kwargs['extra_body'])
        get_llm.cache_clear()
        with patch.object(settings, 'llm_api_key', 'test-not-a-real-key'), patch.object(settings, 'llm_model', 'other-model'):
            with patch('backend.infrastructure.llm.init_chat_model') as factory:
                get_llm()
                self.assertNotIn('extra_body', factory.call_args.kwargs)
