"""Offline integration of the actual planner adapter, Flow, confirmation and uploads."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from structured_fakes import StructuredFakeListChatModel
from backend.engine.builder import build_dialogue_engine
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState
from backend.simulation.output_paths import OutputStore


def plan(slots=None):
    commands = [{'command': 'start_flow', 'flow': 'real_network_generation'}]
    if slots:
        commands.append({'command': 'set_slots', 'slots': slots})
    return json.dumps({'task': {'commands': commands}, 'chitchat': None})


class Manager:
    def __init__(self):
        self.calls = []
    async def submit_network(self, **kwargs):
        self.calls.append(kwargs)
        return {'job_id': 'job', 'network_id': 'network', 'status': 'PENDING'}


class NewNetworkFlowTests(unittest.IsolatedAsyncioTestCase):
    async def turn(self, engine, state, text):
        return await engine.handle_dialogue(state, UserMessage(state.user_id, str(uuid4()), MessageType.TEXT, text=text))

    async def test_retry_place_reuses_location_and_requires_confirmation(self):
        from unittest.mock import patch
        manager=Manager()
        state=DialogueState('geo-failure')
        engine=build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(
            responses=[plan({'network_type':'real','area_mode':'place_area','location':'广州大学城'})]))
        with patch('backend.task.action.sumo.generate_real_network.resolve_place_area',
                   side_effect=[RuntimeError('服务超时'),([113.36,23.03,113.4,23.07],{})]) as resolve:
            failed=await self.turn(engine,state,'下载广州大学城路网')
            self.assertIn('请重试',failed.messages[1].text)
            again=await self.turn(engine,state,'请重试！')
            self.assertEqual([call.args[1] for call in resolve.await_args_list],['广州大学城']*2)
            self.assertIn('请确认路网生成参数',again.messages[-1].text)
            await self.turn(engine,state,'重试')
            self.assertFalse(manager.calls)
            await self.turn(engine,state,'确认')
            self.assertEqual(manager.calls[0]['parameters']['location'],'广州大学城')

    async def test_directory_summary_and_submitted_directory_are_consistent(self):
        for custom in (None,'tests/results/custom-network'):
            manager=Manager();slots={'network_type':'simplified','nx':3,'ny':3,'road_length_m':300,'lanes':3}
            if custom:slots['output_dir']=custom
            engine=build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(responses=[plan(slots)]))
            state=DialogueState('directory-test');result=await self.turn(engine,state,'生成路网')
            text='\n'.join(m.text or '' for m in result.messages)
            self.assertIn('简化路网：路网规格为 3 × 3',text)
            self.assertIn('回复“取消”将取消当前任务。',text)
            expected=str(Path(custom).resolve()) if custom else f'自动创建 outputs/用户标识/{state.current_session().output_folder}/output_时间后缀/'
            self.assertIn('输出目录：'+expected,text)
            await self.turn(engine,state,'确认')
            self.assertEqual(str(Path(custom).resolve()) if custom else None,manager.calls[0]['parameters'].get('output_dir'))

    async def test_generic_request_collects_type_then_grid_and_confirms_only_once(self):
        manager = Manager()
        engine = build_dialogue_engine(job_manager=manager, llm=StructuredFakeListChatModel(responses=[plan(), plan({'nx': 3, 'ny': 4, 'road_length_m': 200, 'lanes': 2})]))
        state = DialogueState('grid-flow')
        result = await self.turn(engine, state, '生成路网')
        self.assertTrue(result.messages[0].text.startswith('好的，接下来我将为您完成路网生成任务！'))
        self.assertNotIn('如需指定输出目录',result.messages[0].text)
        self.assertEqual('请选择路网类型：\n1、真实路网：从 OpenStreetMap 获取路网。\n2、简化路网：生成规则的网格路网。',result.messages[-1].text)
        await self.turn(engine, state, '2')
        self.assertEqual('simplified', state.active_task.slots['network_type'])
        await self.turn(engine, state, '3乘4，道路200米，每方向2车道')
        self.assertEqual('confirm', state.active_task.step_id)
        self.assertEqual([], manager.calls)
        reply = await self.turn(engine, state, '确认')
        self.assertEqual(1, len(manager.calls))
        self.assertEqual('simplified', manager.calls[0]['parameters']['network_type'])
        self.assertTrue(any(m.object and m.object.type == 'job' for m in reply.messages))

    async def test_six_mode_menu_and_step_scoped_numeric_selection(self):
        engine = build_dialogue_engine(llm=StructuredFakeListChatModel(responses=[plan({'network_type': 'real'})]))
        state = DialogueState('real-menu')
        result = await self.turn(engine, state, '下载真实路网')
        menu = '\n'.join(m.text or '' for m in result.messages)
        for text in ('1、边界框 bbox', '2、按地名范围生成', '3、中心坐标＋半径', '4、多边形范围', '5、OD 需求范围', '6、交通分区范围'):
            self.assertIn(text, menu)
        self.assertNotIn('地点＋半径', menu)
        self.assertIn('请选择真实路网获取方式：',menu)
        self.assertNotIn('提供相关参数',menu)
        self.assertFalse(any(getattr(m, 'upload', None) for m in result.messages))
        await self.turn(engine, state, '3')
        self.assertEqual('coordinate_radius', state.active_task.slots['area_mode'])
        self.assertEqual('collect_center_lon', state.active_task.step_id)

    async def test_mode_names_lead_to_only_their_own_parameter_prompt(self):
        cases=[
            ('bbox','边界框 bbox','collect_bbox','西侧经度',None),
            ('place_area','按地名范围生成','collect_place','完整地名',None),
            ('coordinate_radius','中心坐标＋半径','collect_center_lon','经度',None),
            ('polygon','多边形范围','collect_polygon_upload','GeoJSON','.geojson,.json'),
            ('od_extent','OD 需求范围','collect_od_upload','O_lon','.csv'),
            ('taz_extent','交通分区范围','collect_taz_upload','Shapefile','.geojson,.json,.zip'),
        ]
        for mode,name,step,keyword,accept in cases:
            with self.subTest(mode=mode):
                engine=build_dialogue_engine(llm=StructuredFakeListChatModel(responses=[plan({'network_type':'real'}),plan({'area_mode':mode})]))
                state=DialogueState('staged-'+mode)
                menu=await self.turn(engine,state,'生成真实路网')
                self.assertFalse(any(m.upload for m in menu.messages))
                response=await self.turn(engine,state,name)
                self.assertEqual(step,state.active_task.step_id)
                self.assertIn(keyword,response.messages[-1].text)
                self.assertNotIn('请选择真实路网获取方式',response.messages[-1].text)
                control=response.messages[-1].upload
                if accept is None:
                    self.assertIsNone(control)
                else:
                    self.assertEqual('上传相关文件',control['label'])
                    self.assertEqual(mode,control['role'])
                    self.assertEqual(mode,control['resource_type'])
                    self.assertEqual(accept,control['accept'])
                    if mode!='od_extent': self.assertNotIn('O_lon',response.messages[-1].text)
                    if mode!='taz_extent': self.assertNotIn('Shapefile',response.messages[-1].text)

    async def test_output_edit_revokes_confirmation(self):
        from backend.task.flow.network_policy import NetworkPolicy
        engine = build_dialogue_engine(llm=StructuredFakeListChatModel(responses=[plan({'area_mode': 'bbox', 'bbox': [116.39,39.90,116.40,39.91]})]))
        state = DialogueState('path-edit')
        await self.turn(engine, state, '下载bbox')
        old = state.active_task.summary_fingerprint
        flow = engine.task_handler.flows.get_flow_by_id('real_network_generation')
        NetworkPolicy().apply_updates(state, flow, {'output_dir': 'outputs/custom-case'}, engine.task_handler.processor, engine.task_handler.flows)
        self.assertIsNone(state.active_task.confirmed_fingerprint)
        self.assertIsNone(state.active_task.summary_fingerprint)
        self.assertNotEqual(old, state.active_task.summary_fingerprint)

    async def test_changed_confirmation_is_refreshed_before_execution(self):
        manager = Manager()
        engine = build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(responses=[plan({'area_mode':'bbox','bbox':[116.39,39.90,116.40,39.91]})]))
        state=DialogueState('changed-confirmation')
        await self.turn(engine,state,'下载真实路网')
        state.active_task.slots['network_name']='changed_after_summary'
        response=await self.turn(engine,state,'确认')
        self.assertEqual([],manager.calls)
        self.assertIn('请确认','\n'.join(m.text or '' for m in response.messages))
        self.assertEqual('confirm',state.active_task.step_id)
        await self.turn(engine,state,'确认')
        self.assertEqual(1,len(manager.calls))

    async def test_changed_summary_can_be_canceled_without_reconfirmation(self):
        manager=Manager()
        engine=build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(responses=[plan({'area_mode':'bbox','bbox':[116.39,39.9,116.4,39.91]})]))
        state=DialogueState('changed-summary-cancel')
        await self.turn(engine,state,'下载真实路网')
        state.active_task.summary_fingerprint='tampered-fingerprint'
        await self.turn(engine,state,'取消')
        self.assertIsNone(state.active_task)
        self.assertEqual([],manager.calls)


class CustomOutputTests(unittest.TestCase):
    def test_custom_directory_reuse_is_owned_and_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / 'chosen'
            target.mkdir()
            other = target / 'existing.txt'
            other.write_text('keep')
            store = OutputStore(root / 'outputs')
            directory, binding = store.allocate_custom('U1', str(target), 'network-1')
            self.assertEqual(target.resolve(), directory)
            self.assertEqual(directory, store.resolve(__import__('hashlib').sha256(b'U1').hexdigest(), 'network-1', str(directory), binding))
            with self.assertRaises(ValueError):
                store.resolve(__import__('hashlib').sha256(b'U2').hexdigest(), 'network-1', str(directory), binding)
            self.assertEqual('keep', other.read_text())
            self.assertTrue(binding['manifest_name'].startswith('manifest_'))


class FailedCustomSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_failure_never_removes_preexisting_custom_directory(self):
        from unittest.mock import AsyncMock, Mock
        from backend.simulation.jobs import NetworkJobManager
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            scalar=AsyncMock(return_value=None)
            flush=AsyncMock(side_effect=RuntimeError('injected database failure'))
            rollback=AsyncMock()
            add_all=Mock()
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            chosen=root/'user-existing-empty-folder'
            chosen.mkdir()
            manager=NetworkJobManager(lambda:Session(),root/'outputs',None)
            manager._started=True
            with self.assertRaisesRegex(RuntimeError,'injected'):
                await manager.submit_network('alice',{'output_dir':str(chosen)},'request', session_id='session-a')
            self.assertTrue(chosen.is_dir(),'Database failure must preserve the user-owned directory')


if __name__ == '__main__':
    unittest.main()
