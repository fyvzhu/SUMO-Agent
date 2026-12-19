"""Output-directory discoverability across real dialogue flows and task lifecycle."""
import tempfile, unittest
from pathlib import Path
from uuid import uuid4
from helpers import ROOT
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan

INTRO='如需指定'
CHANGE='如需更改输出目录'

class Planner:
    def __init__(self, turns):self.turns=iter(turns)
    async def predict(self,state,**kwargs):
        flow,slots=next(self.turns);commands=[]
        if flow:commands.append({'command':'start_flow','flow':flow})
        if slots:commands.append({'command':'set_slots','slots':slots})
        return TurnPlan.from_dict({'task':{'commands':commands},'chitchat':None})

class Manager:
    def __init__(self):self.calls=[]
    async def list_networks(self,owner,session_id=None):return []
    async def submit_network(self,**kwargs):
        self.calls.append(kwargs)
        return {'job_id':'job','network_id':'network','status':'PENDING'}

class OutputGuidanceTests(unittest.IsolatedAsyncioTestCase):
    async def turn(self,engine,state,text):
        response=await engine.handle_dialogue(state,UserMessage(state.user_id,uuid4().hex,MessageType.TEXT,text=text))
        return '\n'.join(m.text or '' for m in response.messages)

    async def test_all_22_entries_defer_guidance_until_confirmation(self):
        cases=[('real_network_generation',{'network_type':'real','area_mode':mode}) for mode in
            ('bbox','place_area','coordinate_radius','polygon','od_extent','taz_extent')]
        cases += [('real_network_generation',{'network_type':'simplified'})]
        cases += [('network_edit',{'edit_operation':op}) for op in
            ('set_speed','delete_edges','set_lane_count','set_permissions','set_oneway','set_connections','crop','add_edge')]
        cases += [('traffic_generation',{'method':method}) for method in
            ('random','od_pair','geo_od','taz_od','turn_ratio','detector','gps')]
        for flow,slots in cases:
            with self.subTest(flow=flow,slots=slots):
                manager=Manager();engine=build_dialogue_engine(job_manager=manager,planner=Planner([(flow,slots)]))
                state=DialogueState('directory-entry')
                text=await self.turn(engine,state,'开始任务')
                self.assertEqual(0,text.count(INTRO))
                self.assertNotIn(CHANGE,text)
                self.assertFalse(manager.calls)

    async def test_coordinate_collection_does_not_repeat_intro_and_summary_allows_change(self):
        engine=build_dialogue_engine(job_manager=Manager(),planner=Planner([
            ('real_network_generation',{'network_type':'real','area_mode':'coordinate_radius'}),
            (None,{'center_lon':116.397}),(None,{'center_lat':39.908}),(None,{'radius_km':2})]))
        state=DialogueState('coordinate-guide')
        self.assertNotIn(INTRO,await self.turn(engine,state,'坐标加半径'))
        for text in ('116.397','39.908'):
            response=await self.turn(engine,state,text)
            self.assertNotIn(INTRO,response);self.assertNotIn(CHANGE,response)
        summary=await self.turn(engine,state,'2公里')
        self.assertIn(INTRO,summary);self.assertNotIn(CHANGE,summary)
        self.assertIn('输出目录：自动创建 outputs/用户标识/',summary)
        self.assertEqual('confirm',state.active_task.step_id)

    async def test_direct_path_and_default_reply_both_require_reconfirmation(self):
        slots = dict(network_type='simplified', nx=4, ny=4, road_length_m=400, lanes=3)
        manager = Manager()
        engine = build_dialogue_engine(job_manager=manager, planner=Planner([('real_network_generation', slots)]))
        state = DialogueState('direct-directory')
        summary = await self.turn(engine, state, '生成 4×4 的简化路网')
        self.assertIn(INTRO, summary)
        self.assertNotIn(CHANGE, summary)
        for directory in (Path(r'D:\SUMO'), Path(tempfile.gettempdir()) / 'SUMO 输出'):
            if not directory.is_absolute():
                continue
            original = state.active_task.interaction['id']
            changed = await self.turn(engine, state, str(directory))
            self.assertIn('输出目录：' + str(directory.resolve()), changed)
            self.assertNotIn(INTRO, changed)
            self.assertNotEqual(original, state.active_task.interaction['id'])
            self.assertIsNone(state.active_task.confirmed_fingerprint)
            self.assertEqual(400, state.active_task.slots['road_length_m'])
        reset = await self.turn(engine, state, '使用默认目录')
        self.assertIn('输出目录：自动创建 outputs/用户标识/', reset)
        self.assertNotIn('output_dir', state.active_task.slots)
        self.assertFalse(manager.calls)
        await self.turn(engine, state, '确认')
        self.assertEqual(1, len(manager.calls))
        self.assertNotIn('output_dir', manager.calls[0]['parameters'])

    async def test_complete_input_still_explains_directory_and_replacement_requires_new_confirmation(self):
        with tempfile.TemporaryDirectory() as temporary:
            chosen=str(Path(temporary)/'new-output')
            slots={'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1}
            manager=Manager();engine=build_dialogue_engine(job_manager=manager,planner=Planner([
                ('real_network_generation',slots),(None,{'output_dir':chosen})]))
            state=DialogueState('complete-directory')
            first=await self.turn(engine,state,'完整参数生成网格')
            self.assertIn(INTRO,first);self.assertNotIn(CHANGE,first)
            original=state.active_task.summary_fingerprint
            changed=await self.turn(engine,state,'输出目录为 '+chosen)
            self.assertIn('输出目录：'+chosen,changed);self.assertNotIn(CHANGE,changed)
            self.assertNotIn(INTRO,changed);self.assertFalse(manager.calls)
            self.assertNotEqual(original,state.active_task.summary_fingerprint)
            self.assertIsNone(state.active_task.confirmed_fingerprint)
            await self.turn(engine,state,'确认')
            self.assertEqual(chosen,manager.calls[0]['parameters']['output_dir'])

    async def test_no_directory_in_interrupted_or_resumed_greeting(self):
        engine=build_dialogue_engine(job_manager=Manager(),planner=Planner([
            ('real_network_generation',{'network_type':'simplified','nx':3}),
            ('network_query',{}),('real_network_generation',{}),
            ('real_network_generation',{'network_type':'simplified'})]))
        state=DialogueState('resume-guide')
        self.assertNotIn(INTRO,await self.turn(engine,state,'先生成网格'))
        original=state.active_task.task_id
        self.assertNotIn(INTRO,await self.turn(engine,state,'先查询路网'))
        resumed=await self.turn(engine,state,'继续刚才的路网生成')
        self.assertEqual(original,state.active_task.task_id);self.assertNotIn(INTRO,resumed)
        state.new_session()
        self.assertNotIn(INTRO,await self.turn(engine,state,'新会话生成网格'))

    async def test_path_during_collection_then_explicit_opening(self):
        chosen = str(Path(tempfile.gettempdir()) / '新 输出')
        engine=build_dialogue_engine(job_manager=Manager(),planner=Planner([
            ('real_network_generation',{'network_type':'simplified'}),
            (None,{'nx':3,'ny':3,'road_length_m':200,'lanes':2}),
            ('real_network_generation',{'network_type':'simplified','output_dir':chosen})]))
        state=DialogueState('directory-choice')
        await self.turn(engine,state,'网格')
        self.assertNotIn(INTRO,await self.turn(engine,state,chosen))
        self.assertIn(chosen,await self.turn(engine,state,'3x3 200m 2车道'))
        state.new_session()
        self.assertNotIn(INTRO,await self.turn(engine,state,'网格，自定义目录'))

    async def test_read_only_query_never_asks_for_output_directory(self):
        engine=build_dialogue_engine(job_manager=Manager(),planner=Planner([('network_query',{})]))
        text=await self.turn(engine,DialogueState('readonly-guide'),'查询路网')
        self.assertNotIn(INTRO,text);self.assertNotIn(CHANGE,text)

    async def test_unusable_custom_directory_is_explained_without_fallback_or_losing_task(self):
        from unittest.mock import AsyncMock
        from backend.simulation.jobs import NetworkJobManager
        class Session:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            scalar=AsyncMock(return_value=None)
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);chosen=root/'occupied.txt';chosen.write_text('keep',encoding='utf-8')
            manager=NetworkJobManager(lambda:Session(),root/'outputs',None);manager._started=True
            engine=build_dialogue_engine(job_manager=manager,planner=Planner([
                ('real_network_generation',{'network_type':'simplified','nx':3,'ny':3,
                    'road_length_m':100,'lanes':1,'output_dir':str(chosen)})]))
            state=DialogueState('invalid-directory')
            await self.turn(engine,state,'生成到指定目录')
            try:response=await self.turn(engine,state,'确认')
            except OSError as exc:self.fail('Directory failure escaped the dialogue: '+str(exc))
            self.assertIn('输出目录无法使用',response);self.assertIn('重新确认',response)
            self.assertIsNotNone(state.active_task);self.assertIsNone(state.active_task.confirmed_fingerprint)
            self.assertEqual(str(chosen),state.active_task.slots['output_dir'])
            self.assertEqual('keep',chosen.read_text(encoding='utf-8'))
            self.assertFalse(manager._tasks)
            self.assertFalse(list((root/'outputs').glob('**/output_*')))

    async def test_new_configured_file_flow_inherits_guidance_without_engine_id_changes(self):
        import yaml
        from backend.engine.builder import FLOW_CONFIG_DIR
        with tempfile.TemporaryDirectory() as temporary:
            config=Path(temporary)/'extra.yml'
            config.write_text(yaml.safe_dump({'slots':{'amount':{'type':'number'},'output_dir':{'type':'string'}},
                'flows':{'report_export':{'name':'报告生成','supports_output_dir':True,
                    'input_slots':['amount','output_dir'],'steps':[
                        {'id':'start','type':'start','next':'collect'},
                        {'id':'collect','type':'collect','slot_name':'amount','response':{'text':'请输入数量'},'next':'confirm'},
                        {'id':'confirm','type':'confirm','next':'end'},
                        {'id':'end','type':'end','next':[]}]}}},allow_unicode=True),encoding='utf-8')
            engine=build_dialogue_engine(planner=Planner([('report_export',{}),(None,{'amount':2})]),
                flow_files=[FLOW_CONFIG_DIR/'system_flows.yml',config])
            state=DialogueState('custom-report')
            text=await self.turn(engine,state,'生成报告')
            self.assertNotIn(INTRO,text);self.assertIn('请输入数量',text)
            self.assertNotIn(CHANGE,await self.turn(engine,state,'2'))
