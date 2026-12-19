"""Use production file registration, dialogues, isolated MySQL and native SUMO."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from helpers import JobCase, ROOT
from backend.config.config import settings
from backend.domain.state import DialogueState
from backend.domain.messages import UserMessage, MessageType
from backend.engine.builder import build_dialogue_engine
from backend.service.path_inputs import checked_input, split_paths
from backend.skill_runtime.runtime import SkillRuntime
from backend.uploads.store import UploadStore
from test_output_guidance import Planner


class InputPaths(unittest.TestCase):
    def test_paths_with_spaces_and_multiple_files(self):
        base = Path(tempfile.gettempdir()) / 'SUMO 输出'
        a, b = base / '道路 1.net.xml', base / '计数.csv'
        files, dirs, _ = split_paths(f'使用 {a} 和 {b}，输出到 {base}')
        self.assertEqual(([str(a), str(b)], [str(base)]), (files, dirs))
        self.assertEqual([str(base)], split_paths(str(base))[1])
        self.assertEqual([str(base)], split_paths(f'请保存到{base}并确认提交任务')[1])

    def test_outside_roots_and_link_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, 'local_input_roots', str(Path(tmp) / 'shared')
        ):
            src = Path(tmp) / 'data.csv'
            src.write_bytes(b'private')
            with self.assertRaises(ValueError):
                checked_input(str(src))
            shared = Path(tmp) / 'shared'
            shared.mkdir()
            (shared / 'linked.csv').hardlink_to(src)
            with self.assertRaises(ValueError):
                checked_input(str(shared / 'linked.csv'))


class FileDialogue(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.manager.skill_runtime = SkillRuntime(ROOT / 'backend/sumo_skills', timeout_seconds=60)
        self.manager.upload_store = UploadStore(self.root / 'uploads')
        self.shared = self.root / 'inputs'
        self.shared.mkdir()
        self.enterContext(patch.object(settings, 'local_input_roots', str(self.shared)))
        self.state = DialogueState('alice')
        self.sid = self.state.new_session().session_id
        job = await self.manager.submit_network(
            'alice',
            dict(network_type='simplified', nx=3, ny=3, road_length_m=100, lanes=2),
            'src',
            session_id=self.sid,
        )
        await self.manager._tasks[job['id']]
        self.source = await self.manager.artifact('alice', job['network_id'], 'network')
        self.edge = next(iter((await self.manager.source_catalog('alice', job['network_id'])).edges))
        self.net = self.shared / '测试 路网.net.xml'
        self.net.write_bytes(self.source.read_bytes())
        self.source_id = job['network_id']

    async def turn(self, text):
        result = await self.dialogue.handle_dialogue(
            self.state, UserMessage('alice', uuid4().hex, MessageType.TEXT, text=text)
        )
        return '\n'.join(m.text or '' for m in result.messages)

    async def test_directory_and_confirm_together_rebuilds_summary_without_replanning(self):
        self.dialogue = build_dialogue_engine(job_manager=self.manager, planner=Planner([
            ('network_edit', dict(edit_operation='set_lane_count', edge_ids=['left2A2'], num_lanes=4))
        ]))
        self.assertIn('新车道数', await self.turn(f'修改 {self.net} 的车道数'))
        directory = self.source.parent
        reply = await self.turn(f'请输出到{directory}，并确认提交任务')
        self.assertNotIn('重试', reply)
        self.assertIn('输出目录：' + str(directory), reply)
        self.assertIn('left2A2', reply)
        self.assertIsNone(self.state.active_task.confirmed_fingerprint)
        self.assertEqual(1, len(await self.manager.list_jobs('alice', session_id=self.sid)))
        await self.turn('确认')
        job = (await self.manager.list_jobs('alice', session_id=self.sid))[0]
        if job['id'] in self.manager._tasks:
            await self.manager._tasks[job['id']]
        row = await self.manager.get_job('alice', job['id'], session_id=self.sid)
        self.assertEqual('SUCCESS', row['status'], row)
        self.assertNotIn('重试', row['notification'])
        edited = await self.manager.artifact('alice', job['network_id'], 'network')
        self.assertEqual(directory, edited.parent)
        self.assertNotEqual(self.source, edited)

    async def test_query_edit_path_in_new_directory_and_registered_resource(self):
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager,
            planner=Planner(
                [
                    ('network_query', dict(query_action='summary', network_reference='wrong.net.xml')),
                    ('network_edit', dict(edit_operation='set_speed', edge_ids=[self.edge], speed_kmh=30)),
                    ('network_query', dict(query_action='summary')),
                ]
            ),
        )
        original = self.net.read_bytes()
        self.assertIn('路网概况', await self.turn(f'查询 {self.net} 的路网概况'))
        text = await self.turn(f'修改 {self.net} 的限速')
        self.assertNotIn('原路网所在目录', text)
        self.assertIn('如需指定输出目录', text)
        self.assertIn('新限速：30 km/h', text)
        self.assertNotIn('speed_kmh', text)
        await self.turn('确认')
        job = (await self.manager.list_jobs('alice', session_id=self.sid))[0]
        if job['id'] in self.manager._tasks:
            await self.manager._tasks[job['id']]
        row = await self.manager.get_job('alice', job['id'], session_id=self.sid)
        self.assertEqual('SUCCESS', row['status'], row)
        self.assertNotIn(str(self.shared), row['notification'])
        self.assertEqual(original, self.net.read_bytes())
        modified = await self.manager.artifact('alice', job['network_id'], 'network')
        self.assertNotEqual(self.shared, modified.parent)
        self.assertEqual([modified],list(modified.parent.iterdir()))
        self.assertIn('路网概况', await self.turn('查询 ' + str(modified)))
        self.assertEqual(3, len(await self.manager.list_networks('alice', self.sid)))
        self.state.new_session()
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager, planner=Planner([('network_query', dict(query_action='summary'))])
        )
        self.assertIn('无权', await self.turn('查询 ' + str(modified)))

    async def test_bad_initial_path_offers_replacement_before_running(self):
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager, planner=Planner([('network_query', dict(query_action='summary'))])
        )
        response = await self.turn('查询 ' + str(self.shared / 'missing.net.xml'))
        self.assertIn('上传相关文件', response)
        self.assertNotIn('路网概况：', response)
        self.assertIn('路网概况', await self.turn(str(self.net)))

    async def test_original_changed_before_confirmation_does_not_create_job(self):
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager,
            planner=Planner(
                [('network_edit', dict(edit_operation='set_speed', edge_ids=[self.edge], speed_kmh=25))]
            ),
        )
        await self.turn('修改 ' + str(self.net))
        self.net.write_bytes(b'changed')
        response = await self.turn('确认')
        self.assertIn('请重新提供路网文件', response)
        self.assertEqual(1, len(await self.manager.list_jobs('alice', session_id=self.sid)))
        self.assertFalse(list(self.shared.glob('edited_network*')))

    async def test_repeated_edits_and_explicit_directory(self):
        source = self.source_id
        directories = [self.source.parent, self.source.parent, self.root / 'custom']
        initial = self.source.read_bytes()
        for i, d in enumerate(directories):
            params = dict(
                operation='set_speed',
                edge_ids=[self.edge],
                speed_kmh=21 + i,
                source_sha256=(await self.manager.source_catalog('alice', source)).source_sha256,
            )
            if i == 2:
                params['output_dir'] = str(d)
            job = await self.manager.submit_edit(
                'alice', source, params, 'change-' + str(i), session_id=self.sid
            )
            await self.manager._tasks[job['id']]
            source = job['network_id']
            path = await self.manager.artifact('alice', source, 'network')
            if i==2: self.assertEqual(d,path.parent)
            else: self.assertNotEqual(d, path.parent)
        self.assertEqual(initial, self.source.read_bytes())
        self.assertEqual(0, len(list(self.source.parent.glob('edited_network_*.net.xml'))))
        self.assertEqual(0, len(list(self.source.parent.glob('manifest_*.json'))))

    async def test_path_while_collecting_and_refuse_cross_session(self):
        self.state.new_session()
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager, planner=Planner([('network_query', dict(query_action='summary'))])
        )
        text = await self.turn('查询')
        self.assertIn('文件路径', text)
        self.assertIn('无权', await self.turn(str(self.source)))
        self.assertIn('路网概况', await self.turn(str(self.net)))

    async def test_path_pair_for_traffic(self):
        a = self.shared / 'matrix.csv'
        b = self.shared / 'zones.xml'
        a.write_text('origin_zone,destination_zone,begin,end,vehicle_count\nA,B,0,60,5\n')
        b.write_text('<tazs><taz id="A" edges="A0B0"/><taz id="B" edges="B0C0"/></tazs>')
        self.dialogue = build_dialogue_engine(
            job_manager=self.manager,
            planner=Planner([('traffic_generation', dict(method='taz_od', network_id=self.source_id))]),
        )
        await self.turn('分区OD '+self.source_id)
        await self.turn(str(a) + '\n' + str(b))
        self.assertEqual({'zones', 'od_matrix'}, set(self.state.active_task.slots['inputs']))
