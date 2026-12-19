"""Offline reproductions: OSM retries, malformed plan recovery, and two-track execution.

These use a scripted model/HTTP transport to test mechanisms. Real model measurements
are in run_followup_live.py; do not present these as intent-accuracy measurements.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from langchain_core.callbacks import BaseCallbackHandler
from structured_fakes import StructuredFakeListChatModel as FakeListChatModel
from backend.domain.messages import MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.infrastructure.sumo import real_network as rn
from backend.plan.planner import PlanSchemaError
from backend.plan.turn_plan import TurnPlan

FIXTURE = (ROOT / 'tests/fixtures/roads.osm.xml').read_bytes()
START = {'task': {'commands': [{'command': 'start_flow', 'flow': 'real_network_generation'}]},
         'chitchat': None}
BAD_NESTING = {'task': {'commands': START['task']['commands'], 'chitchat': None}}


class Counter(BaseCallbackHandler):
    def __init__(self):
        self.calls = 0
    def on_llm_end(self, response, **kwargs):
        self.calls += 1


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ordering=patch.object(rn,'_map_eligible',return_value=False);ordering.start();self.addCleanup(ordering.stop)
    async def exercise(self, bodies):
        urls = []
        def respond(request):
            if request.method=='GET':return httpx.Response(503)
            index = len(urls)
            urls.append(str(request.url))
            status, body = bodies[min(index, len(bodies) - 1)]
            return httpx.Response(status, content=body)
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock) as sleep:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await rn._download_osm(client, [116.39,39.90,116.41,39.92])
        return result, urls, sleep.await_count

    async def test_502_tries_backup_before_retrying_the_unavailable_primary(self):
        result, urls, delays = await self.exercise([(502, b'Bad Gateway'), (200, FIXTURE)])
        self.assertEqual((FIXTURE, rn.OVERPASS_ENDPOINTS[1]), result)
        self.assertEqual(list(rn.OVERPASS_ENDPOINTS), urls)
        self.assertEqual(0, delays)

    async def test_200_error_html_is_retried_and_never_accepted_as_osm(self):
        result, urls, _ = await self.exercise([(200, b'<!DOCTYPE html><html>server database failed</html>'), (200, FIXTURE)])
        self.assertEqual(FIXTURE, result[0])
        self.assertEqual(2, len(urls))

    async def test_failed_round_is_retried_and_backup_succeeds(self):
        result, urls, _ = await self.exercise([(502, b'gateway')] * 3 + [(200, FIXTURE)])
        self.assertEqual(rn.OVERPASS_ENDPOINTS[1], result[1])
        self.assertEqual(list(rn.OVERPASS_ENDPOINTS) * 2, urls)

    async def test_recovery_after_two_overloaded_rounds_uses_exponential_backoff(self):
        calls = []
        def respond(request):
            if request.method=='GET':return httpx.Response(503)
            calls.append(request)
            return httpx.Response(502, content=b'queue full') if len(calls) <= 4 else httpx.Response(200, content=FIXTURE)
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock) as sleep:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await rn._download_osm(client, [116.39,39.90,116.41,39.92])
        self.assertEqual((FIXTURE, rn.OVERPASS_ENDPOINTS[0]), result)
        self.assertEqual([2, 4], [call.args[0] for call in sleep.await_args_list])

    async def test_failure_is_reported_only_after_all_six_attempts(self):
        urls = []
        def fail(request):
            if request.method=='GET':return httpx.Response(503)
            urls.append(str(request.url))
            return httpx.Response(502, content=b'gateway')
        with patch.object(rn.asyncio, 'sleep', new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
                with self.assertRaisesRegex(RuntimeError, '可用下载服务均已尝试'):
                    await rn._download_osm(client, [116.39,39.90,116.41,39.92])
        self.assertEqual(list(rn.OVERPASS_ENDPOINTS) * 3, urls)


class PlanContractTests(unittest.IsolatedAsyncioTestCase):
    def state(self):
        state = DialogueState('followup-offline')
        state.start_session()
        state.begin_turn(UserMessage(state.user_id, 'one', MessageType.TEXT, text='我想下载路网'))
        return state

    async def test_misnested_tracks_remain_invalid_in_current_parser(self):
        with self.assertRaisesRegex(ValueError, 'task must contain'):
            TurnPlan.from_dict(BAD_NESTING)

    async def test_one_bad_generation_is_retried_then_valid_plan_is_returned(self):
        counter = Counter()
        model = FakeListChatModel(responses=[json.dumps(BAD_NESTING), json.dumps(START)], callbacks=[counter])
        engine = build_dialogue_engine(llm=model)
        plan = await engine.turn_planner.predict(self.state(), flows=engine.task_handler.flows)
        self.assertEqual(2, counter.calls)
        self.assertEqual('real_network_generation', plan.task.commands[0].flow)

    async def test_two_bad_generations_still_raise_schema_error(self):
        counter = Counter()
        engine = build_dialogue_engine(llm=FakeListChatModel(responses=[json.dumps(BAD_NESTING)], callbacks=[counter]))
        with self.assertRaises(PlanSchemaError):
            await engine.turn_planner.predict(self.state(), flows=engine.task_handler.flows)
        self.assertEqual(2, counter.calls)

    async def test_removed_knowledge_is_rejected_without_execution(self):
        model = FakeListChatModel(responses=['{"task":null,"knowledge":{"intents":["sumo_usage"]},"chitchat":null}'])
        engine = build_dialogue_engine(llm=model)
        self.assertFalse(hasattr(engine, 'knowledge_handler'))
        state = DialogueState('followup-offline')
        result = await engine.handle_dialogue(state, UserMessage(state.user_id, 'one', MessageType.TEXT, text='SUMO是什么？'))
        self.assertTrue(result.messages)
        self.assertIsNone(state.active_task)

    async def test_chitchat_runs_its_handler(self):
        model = FakeListChatModel(responses=['{"task":null,"chitchat":{}}', '你好，我是 SUMO Agent。'])
        engine = build_dialogue_engine(llm=model)
        handler = AsyncMock(wraps=engine.chit_chat_handler.handle)
        engine.chit_chat_handler.handle = handler
        state = DialogueState('followup-offline')
        result = await engine.handle_dialogue(state, UserMessage(state.user_id, 'one', MessageType.TEXT, text='你好'))
        handler.assert_awaited_once()
        self.assertIn('SUMO Agent', result.messages[0].text)

    async def test_multitrack_clarification_then_task_selection_and_slot_collection(self):
        mixed = {**START, 'chitchat': {}}
        slots = {'task': {'commands': [{'command': 'set_slots', 'slots': {
            'area_mode': 'bbox', 'bbox': [116.4, 39.9, 116.5, 40.0]}}]}, 'chitchat': None}
        model = FakeListChatModel(responses=[json.dumps(mixed), json.dumps(START), json.dumps(slots)])
        engine = build_dialogue_engine(llm=model)
        state = DialogueState('followup-offline')
        async def say(mid, text):
            return await engine.handle_dialogue(state, UserMessage(state.user_id, mid, MessageType.TEXT, text=text))
        first = await say('one', '下载路网，并解释 SUMO。')
        self.assertIn('任务和对话', first.messages[0].text)
        self.assertIsNone(state.active_task)
        await say('two', '先下载路网。')
        self.assertEqual('choose_type', state.active_task.step_id)
        await say('three', 'bbox=[116.4,39.9,116.5,40.0]')
        self.assertEqual('confirm', state.active_task.step_id)
        await say('four', '取消')
        self.assertIsNone(state.active_task)


if __name__ == '__main__':
    unittest.main(verbosity=2)
