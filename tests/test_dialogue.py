import copy
import sys
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.domain.messages import MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan


class ScriptedPlanner:
    def __init__(self):
        self.plans, self.calls = deque(), 0

    async def predict(self, *args, **kwargs):
        self.calls += 1
        plan = self.plans.popleft()
        if isinstance(plan, Exception):
            raise plan
        return TurnPlan.from_dict(plan)


class FakeJobManager:
    def __init__(self):
        self.requests, self.lookups, self.jobs = [], [], {}

    async def submit_network(self, *, owner_id, parameters, request_id, session_id=None):
        self.requests.append(copy.deepcopy(dict(owner_id=owner_id, parameters=parameters, request_id=request_id, session_id=session_id)))
        key = (owner_id, request_id)
        if key not in self.jobs:
            job_id = f'job-{len(self.jobs) + 1}'
            self.jobs[key] = dict(id=job_id, job_id=job_id, network_id=f'net-{len(self.jobs) + 1}',
                                  status='QUEUED', progress=0, parameters=copy.deepcopy(parameters), error=None)
        return copy.deepcopy(self.jobs[key])

    async def get_job(self, *, owner_id, job_id, session_id=None):
        self.lookups.append((owner_id, 'job', job_id))
        return next((copy.deepcopy(job) for (owner, _), job in self.jobs.items()
                     if owner == owner_id and job['id'] == job_id), None)

    async def get_network(self, *, owner_id, network_id, session_id=None):
        self.lookups.append((owner_id, 'network', network_id))
        return next((dict(id=network_id, network_id=network_id, status=job['status'], metadata={})
                     for (owner, _), job in self.jobs.items()
                     if owner == owner_id and job['network_id'] == network_id), None)

    async def matching_networks(self, owner_id, reference, session_id=None):
        record = await self.get_network(owner_id=owner_id, network_id=reference, session_id=session_id)
        return [record] if record else []


def task_plan(slots=None, *, start=False):
    commands = [{'command': 'start_flow', 'flow': 'real_network_generation'}] if start else []
    if slots is not None:
        commands.append({'command': 'set_slots', 'slots': slots})
    return {'task': {'commands': commands}}


class DialogueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.planner, self.jobs = ScriptedPlanner(), FakeJobManager()
        self.engine = build_dialogue_engine(job_manager=self.jobs, planner=self.planner)
        self.state = DialogueState(user_id='alice')
        self.serial = 0

    async def say(self, text, plan=None, message_id=None):
        self.serial += 1
        if plan is not None:
            self.planner.plans.append(plan)
        return await self.engine.handle_dialogue(self.state, UserMessage(
            'alice', message_id or f'm-{self.serial}', MessageType.TEXT, text=text))

    def text(self, result):
        return '\n'.join(message.text or '' for message in result.messages)

    async def test_three_modes_collect_multiple_turns_including_zero_coordinates(self):
        cases = [('place_area', [{'location': '北京'}], ['地名']),
                 ('coordinate_radius', [{'center_lon': 0}, {'center_lat': 0}, {'radius_km': 1}],
                  ['经度', '纬度', '半径']), ('bbox', [{'bbox': [0, 0, .01, .01]}], ['bbox'])]
        for mode, updates, prompts in cases:
            with self.subTest(mode=mode):
                self.setUp()
                resolver = AsyncMock(return_value=([116.39, 39.89, 116.41, 39.91], {'display_name': '北京市'}))
                with patch('backend.task.action.sumo.generate_real_network.resolve_place_area', resolver):
                    result = await self.say('生成路网', task_plan({'area_mode': mode}, start=True))
                    for update, prompt in zip(updates, prompts):
                        self.assertIn(prompt, self.text(result))
                        result = await self.say(str(update), task_plan(update))
                        self.assertEqual([], self.jobs.requests)
                self.assertIn('请确认', self.text(result))
                self.assertEqual('confirm', self.state.active_task.step_id)
                if mode == 'coordinate_radius':
                    self.assertEqual(0, self.state.active_task.slots['center_lon'])
                    self.assertEqual(0, self.state.active_task.slots['center_lat'])

    async def test_reject_model_confirmation_and_require_explicit_user_turn(self):
        for injected in ({}, {'user_confirmation': True}):
            with self.subTest(injected=injected):
                self.setUp()
                result = await self.say('直接生成', task_plan(
                    dict(area_mode='coordinate_radius', center_lon=116.4, center_lat=39.9, radius_km=1, **injected), start=True))
                if injected:
                    self.assertIsNone(self.state.active_task)
                    self.assertEqual([], self.jobs.requests)
                    continue
                self.assertIn('请确认', self.text(result))
                self.assertEqual([], self.jobs.requests)
                self.assertIsNone(self.state.active_task.confirmed_fingerprint)
                result = await self.say('确认', message_id='authorization')
                self.assertEqual(1, len(self.jobs.requests))
                self.assertEqual('authorization', self.jobs.requests[0]['request_id'])
                self.assertEqual('alice', self.jobs.requests[0]['owner_id'])
                self.assertEqual('job-1', result.messages[-1].object.id)
                self.assertIn('正在处理，请稍等', self.text(result))
                self.assertEqual(1, self.planner.calls)
                self.assertIsNone(self.state.active_task)

    async def test_explicit_negative_cancel_without_submission(self):
        for text, plan in [('取消', None), ('不要生成', None)]:
            with self.subTest(text=text):
                self.setUp()
                await self.say('生成', task_plan({'area_mode': 'coordinate_radius', 'center_lon': 116.4, 'center_lat': 39.9, 'radius_km': 1}, start=True))
                result = await self.say(text, plan)
                self.assertIn('取消', self.text(result))
                self.assertIsNone(self.state.active_task)
                self.assertEqual([], self.jobs.requests)

    async def test_parameter_edit_invalidates_confirmation_and_requires_new_turn(self):
        await self.say('生成', task_plan({'area_mode': 'coordinate_radius', 'center_lon': 116.4, 'center_lat': 39.9, 'radius_km': 1}, start=True))
        previous = self.state.active_task.summary_fingerprint
        result = await self.say('改成2公里', task_plan({'radius_km': 2}))
        self.assertIn('请确认', self.text(result))
        self.assertNotEqual(previous, self.state.active_task.summary_fingerprint)
        self.assertIsNone(self.state.active_task.confirmed_fingerprint)
        self.assertEqual([], self.jobs.requests)
        await self.say('确认')
        self.assertEqual(2, self.jobs.requests[0]['parameters']['radius_km'])

    async def test_message_replay_and_same_parameters_new_task_have_distinct_requests(self):
        plan = task_plan({'area_mode': 'coordinate_radius', 'center_lon': 116.4, 'center_lat': 39.9, 'radius_km': 1}, start=True)
        summary = await self.say('生成', plan, 'draft-1')
        replay = await self.say('生成', message_id='draft-1')
        self.assertEqual(summary.messages, replay.messages)
        first = await self.say('确认', message_id='confirm-1')
        count = len(self.state.current_session().turns)
        replay = await self.say('确认', message_id='confirm-1')
        self.assertEqual(first.messages, replay.messages)
        self.assertEqual(count, len(self.state.current_session().turns))
        self.assertEqual(1, len(self.jobs.requests))
        await self.say('再生成', plan, 'draft-2')
        second = await self.say('确认', message_id='confirm-2')
        self.assertEqual(['confirm-1', 'confirm-2'], [r['request_id'] for r in self.jobs.requests])
        self.assertEqual(self.jobs.requests[0]['parameters'], self.jobs.requests[1]['parameters'])
        self.assertNotEqual(first.messages[-1].object.id, second.messages[-1].object.id)
