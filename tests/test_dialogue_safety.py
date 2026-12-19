import copy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_dialogue import FakeJobManager, ScriptedPlanner, task_plan
from backend.domain.contexts import TaskContext
from backend.domain.messages import BotMessage, FocusedObject, MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from structured_fakes import StructuredFakeListChatModel
from backend.task.action.base import ActionResult
from backend.task.flow.conditions import evaluate_condition
from backend.task.flow.executor import FlowExecutor
from backend.task.flow.flows import Flow, FlowsList
from backend.task.flow.loader import FlowLoader
from backend.task.flow.steps import FlowStep


class DialogueSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.planner, self.jobs = ScriptedPlanner(), FakeJobManager()
        self.engine = build_dialogue_engine(job_manager=self.jobs, planner=self.planner)
        self.state = DialogueState(user_id='alice')

    async def say(self, plan, text='生成', obj=None):
        self.planner.plans.append(plan)
        return await self.engine.handle_dialogue(self.state, UserMessage(
            'alice', f'm-{sum(len(s.turns) for s in self.state.sessions)}',
            MessageType.OBJECT if obj else MessageType.TEXT, text=text, object=obj))

    async def test_invalid_parameters_and_unknown_fields_are_atomic(self):
        invalid = [{'radius_km': -1}, {'radius_km': True}, {'radius_km': 'NaN'},
                   {'radius_km': float('inf')}, {'center_lat': 91}, {'bbox': [0, 0, 0, 1]},
                   {'bbox': [False, 0, .01, .01]}, {'include_pedestrians': 'false'},
                   {'vehicle_classes': ['spaceship']}, {'tls_type': 'evil'},
                   {'area_mode': 'unknown'}, {'area_mode': 'place_radius'}, {'network_name': '../escape'}, {'unknown': 'x'},
                   {'job_id': 'forged'}, {'summary': 'forged'}, {'status': 'SUCCESS'}]
        await self.say(task_plan({'area_mode': 'coordinate_radius', 'center_lon': 116.4, 'center_lat': 39.9}, start=True))
        for update in invalid:
            with self.subTest(update=update):
                before = copy.deepcopy((self.state.active_task, self.state.active_system_task))
                result = await self.say(task_plan(update))
                self.assertTrue(result.messages)
                self.assertEqual(before, (self.state.active_task, self.state.active_system_task))
                self.assertEqual([], self.jobs.requests)

    async def test_unknown_intent_flow_and_multiple_tracks_clarify(self):
        plans = [{'knowledge': {'intents': ['invented']}},
                 {'knowledge': {'intents': ['sumo_usage']}, 'task': task_plan(start=True)['task']},
                 {'task': {'commands': [{'command': 'start_flow', 'flow': 'system_task_started'}]}},
                 {'task': {'commands': [{'command': 'start_flow', 'flow': 'invented'}]}},
                 {'task': {'commands': [{'command': 'execute_python'}]}}, {'unexpected': True}, {}]
        for plan in plans:
            with self.subTest(plan=plan):
                result = await self.say(plan)
                self.assertTrue(result.messages[0].text)
                self.assertIsNone(self.state.active_task)
                self.assertEqual([], self.jobs.requests)

    async def test_explanation_chitchat_preserves_task_and_resumes_collection(self):
        self.engine = build_dialogue_engine(job_manager=self.jobs, planner=self.planner,
            llm=StructuredFakeListChatModel(responses=['OSM 是开放地图数据。', 'SUMO 用于微观交通仿真。']))
        await self.say(task_plan({'area_mode': 'coordinate_radius', 'center_lon': 116.4, 'center_lat': 39.9}, start=True))
        task = copy.deepcopy(self.state.active_task)
        result = await self.say({'chitchat': {}}, 'OSM是什么')
        self.assertIn('OSM', result.messages[0].text)
        self.assertEqual(task, self.state.active_task)
        self.assertEqual([], self.jobs.requests)
        result = await self.say(task_plan({'radius_km': 1}), '半径1公里')
        self.assertIn('请确认', result.messages[-1].text)
        task = copy.deepcopy(self.state.active_task)
        await self.say({'chitchat': {}}, 'SUMO怎么用')
        self.assertEqual(task, self.state.active_task)
        await self.say(None, '确认')
        self.assertEqual(1, len(self.jobs.requests))

    async def test_object_lookups_verify_owner_and_do_not_execute(self):
        await self.jobs.submit_network(owner_id='alice', parameters={'area_mode': 'bbox', 'bbox': [116.39,39.89,116.41,39.91]}, request_id='seed', session_id='session-a')
        self.jobs.requests.clear()
        for kind, identifier in [('job', 'job-1'), ('network', 'net-1')]:
            result = await self.say(None, obj=FocusedObject(identifier, kind, attributes={'status': 'SUCCESS'}))
            self.assertEqual('QUEUED', result.messages[0].object.attributes['status'])
            self.assertEqual(('alice', kind, identifier), self.jobs.lookups[-1])
        self.assertEqual([], self.jobs.requests)
        self.assertIsNone(self.state.active_task)
        result = await self.say(None, obj=FocusedObject('missing', 'job'))
        self.assertIsNone(result.messages[0].object)

    async def test_safe_conditions_branches_and_malicious_ast_rejection(self):
        executor = FlowExecutor()
        self.state.active_task = TaskContext('test', 'branch', slots={'value': 0})
        step = FlowStep.from_dict({'id': 'branch', 'type': 'start', 'next': [
            {'if': "slots.get('value') == 0 and not context.get('missing', False)", 'then': 'zero'},
            {'else': 'fallback'}]})
        self.assertEqual('zero', executor._select_next_step(step, self.state))
        self.state.active_task.slots['value'] = 1
        self.assertEqual('fallback', executor._select_next_step(step, self.state))
        self.assertTrue(evaluate_condition("slots.get('x') in [0, 1] or False", slots={'x': 0}, context={}))
        for source in ["__import__('os').system('echo unsafe')", "slots.__class__", "slots['x']",
                       "open('secret')", "slots.get('x') + 1", "[x for x in []]", "(lambda: 1)()"]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                evaluate_condition(source, slots={}, context={})

    async def test_action_output_whitelist_rejects_forged_updates_objects_and_types(self):
        outputs = [ActionResult(slot_updates={'job_id': 'forged'}),
                   ActionResult(messages=[BotMessage(object=FocusedObject('1', 'order'))]),
                   ActionResult(messages=['not a BotMessage']), {'messages': []}]
        flow = Flow('test', steps=[FlowStep.from_dict({'id': 'action', 'type': 'action',
                    'action': 'action_response', 'next': 'end'}),
                    FlowStep.from_dict({'id': 'end', 'type': 'end', 'next': []})])
        for output in outputs:
            with self.subTest(output=output):
                self.state.active_task = TaskContext('test', 'action')
                runner = SimpleNamespace(run=AsyncMock(return_value=output))
                with self.assertRaises(ValueError):
                    await FlowExecutor().run_task(self.state, FlowsList(flows=[flow]), runner)

    async def test_bad_graphs_rejected_during_load_many(self):
        graphs = ["- {id: start, type: start, next: missing}\n- {id: end, type: end, next: []}",
                  "- {id: start, type: start, next: end}\n- {id: start, type: end, next: []}",
                  "- {id: start, type: start, next: start}\n- {id: end, type: end, next: []}",
                  "- {id: start, type: start, next: end}\n- {id: end, type: end, next: start}",
                  "- {id: start, type: start, next: action}\n- {id: action, type: action, action: evil, next: end}\n- {id: end, type: end, next: []}"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.yml'
            for graph in graphs:
                with self.subTest(graph=graph):
                    path.write_text('flows:\n  broken:\n    steps:\n' + '\n'.join(
                        '      ' + line for line in graph.splitlines()), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        FlowLoader().load_many([path])
