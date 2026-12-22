"""Public LangGraph events, durable replies and safe retry in the isolated API."""
import asyncio
import json
from unittest.mock import patch
from uuid import uuid4

from agent_model import select, REAL, reply, present
from backend.agent.context_builder import operation_names
from backend.agent.skill_discovery import SKILLS, skill_files
from backend.domain.interaction import numbered_choices
from backend.prompts.loader import context_prompt, system_prompt
from backend.skill_runtime.operation_labels import AREA_LABELS, METHOD_LABELS
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
from test_demand_binding_api import WorkspaceApiCase


def frames(response):
    assert response.headers['content-type'].startswith('text/event-stream')
    return [(part.splitlines()[0][7:], json.loads(part.splitlines()[1][6:]))
            for part in response.text.split('\n\n') if part.startswith('event: ')]


class ProgressStream(WorkspaceApiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.payload = dict(user_id='alice', session_id=self.sid, message_id=uuid4().hex, text='我想下载真实路网')

    async def stream(self):
        return frames(await self.client.post('/api/chat', json=self.payload,
                                             headers={'accept': 'text/event-stream'}))

    async def test_stream_choices_replay_and_history(self):
        question = '范围？\n' + '\n'.join(f'{i}. **{v}**' for i, v in enumerate(AREA_LABELS.values(), 1))
        self.model.queue.extend([*select(REAL), ('validate_task', {}), present(question, *AREA_LABELS.values())])
        events = await self.stream()
        self.assertEqual([name for name, _ in events], ['progress'] * 6 + ['final'])
        self.assertIn('真实路网', events[0][1]['current'])
        self.assertNotIn('/skills', str(events[:-1]))
        self.assertNotIn(self.sid, str(events[:-1]))
        result = events[-1][1]['messages'][0]
        self.assertEqual(result['text'], question)
        report = result['progress']
        self.assertGreaterEqual(report['elapsed_ms'], 0)
        self.assertIsNone(report['current'])
        self.assertEqual(report['steps'], events[-2][1]['steps'])
        self.assertIn('6 项', report['steps'][-1]['detail'])
        self.assertEqual(len(numbered_choices((await self.state()).active_task.interaction)), 6)
        replay = await self.stream()
        self.assertEqual(replay, events[-1:])
        history = await self.client.get('/api/chat/history', params=dict(user_id='alice', session_id=self.sid))
        self.assertEqual(history.json()['messages'][-1]['progress'], report)
        other = await self.create()
        history = await self.client.get('/api/chat/history', params=dict(user_id='alice', session_id=other))
        self.assertEqual(history.json()['messages'], [])
        self.payload['text'] = '不同内容'
        error, = await self.stream()
        self.assertEqual((error[0], error[1]['status']), ('error', 409))

    async def test_progress_precedes_reply_and_disconnect_does_not_repeat_work(self):
        self.model.queue.extend([*select(REAL), reply('请选择范围')])
        original = type(self.model)._agenerate
        release = asyncio.Event()
        waiting = asyncio.Event()
        progress = asyncio.Event()
        incoming = asyncio.Queue()
        incoming.put_nowait(dict(type='http.request', body=json.dumps(self.payload).encode()))
        scope = dict(type='http', asgi={'version': '3.0', 'spec_version': '2.3'},
                     method='POST', path='/api/chat', root_path='', scheme='http',
                     headers=[(b'content-type', b'application/json'), (b'accept', b'text/event-stream')],
                     query_string=b'', http_version='1.1', server=('test', 80), client=('test', 1))

        async def hold_answer(model, messages, **kwargs):
            if len(model.queue) == 1:
                waiting.set()
                await release.wait()
            return await original(model, messages, **kwargs)

        async def send(frame):
            if b'event: progress' in frame.get('body', b''):
                progress.set()

        with patch.object(type(self.model), '_agenerate', hold_answer):
            request = asyncio.create_task(self.app(scope, incoming.get, send))
            try:
                await asyncio.wait_for(asyncio.gather(waiting.wait(), progress.wait()), 8)
                incoming.put_nowait(dict(type='http.disconnect'))
                await asyncio.sleep(0)
                self.assertFalse(request.done())
            finally:
                release.set()
                await asyncio.wait_for(request, 8)

        self.assertEqual(len(self.model.calls), 3)
        event, = await self.stream()
        self.assertEqual(event[0], 'final')
        self.assertEqual(event[1]['messages'][0]['text'], '请选择范围')
        self.assertEqual(len(self.model.calls), 3)

    async def test_disallowed_tool_does_not_leak_or_mark_success(self):
        self.model.queue.extend([('read_file', dict(file_path='/private/hidden-path')), reply('无法读取')])
        events = await self.stream()
        self.assertNotIn('hidden-path', str(events))
        self.assertEqual(events[-1][1]['messages'][0]['progress']['steps'][0]['status'], 'failed')

    async def test_internal_blocks_do_not_enter_stream_or_saved_history(self):
        self.model.queue.append(reply('<think>hidden-marker</think>'))
        final, = await self.stream()
        self.assertEqual(final[1]['messages'][0]['interaction']['kind'], 'system_error')
        history = await self.client.get('/api/chat/history', params=dict(user_id='alice', session_id=self.sid))
        self.assertNotIn('hidden-marker', str(final) + history.text + str((await self.state()).current_session().checkpoint))

    async def test_chitchat_omits_fictitious_progress(self):
        self.model.queue.append(reply('你好'))
        self.payload['text'] = '你好'
        final, = await self.stream()
        self.assertEqual(final[0], 'final')
        self.assertIsNone(final[1]['messages'][0]['progress'])

    def test_prompt_composition_and_candidate_sources(self):
        prompt = system_prompt()
        for heading in ('规则', 'Task结构', 'Chitchat结构', '操作复核', '情境示例', '决定问什么'):
            self.assertIn(heading, prompt)
        value = '{{ 7 * 7 }}'
        self.assertIn(value, context_prompt(value, has_task=False, read=False, final=False))
        for skill, labels in ((REAL, AREA_LABELS), (TRAFFIC_SKILL, METHOD_LABELS)):
            self.assertEqual(operation_names(skill), labels)
        for skill in SKILLS:
            self.assertIn('## ', skill_files()[f'/skills/{skill}/SKILL.md'])
