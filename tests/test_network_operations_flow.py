"""Reuse native edit fixtures to exercise production query/edit dialogue flows."""
import json
import unittest
from uuid import uuid4
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.runtime import SkillRuntime
import test_network_edit as edit_fixtures
from helpers import ROOT


class Planner:
    def __init__(self, flow, updates): self.flow, self.updates = flow, list(updates)
    async def predict(self, state, **kwargs):
        commands = [] if state.active_task else [{'command':'start_flow','flow':self.flow}]
        updates = self.updates.pop(0)
        if commands and self.flow in ('network_query','network_edit') and 'source' in state.pending_turn.user_message.text:
            updates = {'network_id':'source', **updates}
        if updates: commands.append({'command':'set_slots','slots':updates})
        return TurnPlan.from_dict({'task':{'commands':commands},'chitchat':None})


class Manager:
    def __init__(self, source, directory):
        self.source, self.directory, self.calls = source, directory, []
        self.runtime = SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
    async def list_networks(self, owner, session_id=None): return [{'id':'source','parameters':{'network_name':'测试路网'}}]
    async def matching_networks(self, owner, reference, session_id=None):
        return [row for row in await self.list_networks(owner, session_id)
                if reference in {row['id'], row.get('parameters', {}).get('network_name')}]
    async def get_network(self, owner_id, network_id, session_id=None):
        return {'id':network_id,'status':'SUCCESS','network_id':network_id}
    async def source_catalog(self, owner, network_id):
        if owner != 'owner' or network_id != 'source': raise ValueError('Not owned')
        return NetworkCatalog(self.source)
    async def query_network(self, owner, network_id, parameters,session_id=None):
        await self.source_catalog(owner, network_id)
        result = await self.runtime.invoke('network-query-skill', {'source_file':str(self.source),**parameters})
        return result.metadata['result']
    async def submit_edit(self, owner, network_id, parameters, request_id, session_id=None):
        await self.source_catalog(owner, network_id)
        self.calls.append(parameters)
        self.result = await self.runtime.invoke('network-edit-skill',{'source_file':str(self.source),**parameters}, self.directory/'flow-result')
        return {'job_id':'job','network_id':'version','status':'PENDING'}


class OperationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Existing SUMO fixture builder, not another copy of road generation.
        await edit_fixtures.NetworkEditTests.asyncSetUp(self)
        self.manager = Manager(self.source, self.directory)
    async def turn(self, engine, state, text):
        return await engine.handle_dialogue(state,UserMessage(state.user_id,uuid4().hex,MessageType.TEXT,text=text))

    async def test_explicit_output_directory_is_shown_and_bound_to_confirmation(self):
        from unittest.mock import AsyncMock
        chosen=str((self.directory/'chosen-output').resolve())
        updates={'edit_operation':'set_speed','edge_ids':['east'],'speed_kmh':30,'output_dir':chosen}
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[updates]))
        self.manager.submit_edit=AsyncMock(return_value={'job_id':'job','network_id':'version','status':'PENDING'})
        state=DialogueState('owner');result=await self.turn(engine,state,'使用路网 source，修改限速，指定输出目录')
        self.assertIn('输出目录：'+chosen,'\n'.join(m.text or '' for m in result.messages))
        self.assertFalse(self.manager.submit_edit.called)
        await self.turn(engine,state,'确认')
        self.assertEqual(chosen,self.manager.submit_edit.call_args.args[2]['output_dir'])
    async def test_all_eight_operations_confirm_then_invoke_registered_skill(self):
        cases = [
            {'edit_operation':'set_speed','road_name':'人民路-east','speed_kmh':30},
            {'edit_operation':'delete_edges','edge_ids':['east']},
            {'edit_operation':'set_lane_count','edge_ids':['east'],'num_lanes':1},
            {'edit_operation':'set_permissions','lane_ids':['east_0'],'disallow':['truck']},
            {'edit_operation':'set_oneway','edge_ids':['east','east_reverse'],'keep_edge_ids':['east']},
            {'edit_operation':'set_connections','connections_json':json.dumps([{'from_edge':'east','to_edge':'north','from_lane':0,'to_lane':0,'action':'delete'}])},
            {'edit_operation':'crop','crop_edge_ids':['east','north','west','south']},
            {'edit_operation':'add_edge','new_edge_json':json.dumps({'id':'diagonal','from_junction':'n0','to_junction':'n2','num_lanes':1,'speed_kmh':30,'name':'新增道路','geometry':'straight','bidirectional':True},ensure_ascii=False)},
        ]
        for i, updates in enumerate(cases):
            with self.subTest(operation=updates['edit_operation']):
                self.manager = Manager(self.source, self.directory/str(i))
                engine = build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[updates]))
                state = DialogueState('owner')
                preview = await self.turn(engine,state,'使用路网 source，修改路网')
                self.assertEqual(1, sum((m.text or '').count('如需指定输出目录') for m in preview.messages))
                self.assertIn('请确认路网修改', '\n'.join(m.text or '' for m in preview.messages))
                self.assertEqual([],self.manager.calls)
                descriptor=preview.messages[-1].visualization
                self.assertEqual('planned',descriptor['stage'])
                self.assertEqual(state.active_task.task_id,descriptor['task_id'])
                self.assertEqual(self.sha,descriptor['expected_source_sha256'])
                result = await self.turn(engine,state,'确认')
                self.assertTrue(any(m.object and m.object.type=='job' for m in result.messages))
                self.assertIsNone(state.active_task)
                self.assertTrue(self.manager.result.metadata['validated'])
                visual=await self.manager.runtime.invoke('network-visualization-skill',{
                    'source_file':str(self.manager.result.artifacts['network']),'other_file':str(self.source),'operation':'diff'})
                self.assertTrue(any(visual.metadata['result']['changes'][k] for k in (
                    'added_edges','deleted_edges','changed_edges','added_connections','deleted_connections')))
                self.assertEqual(self.original,self.source.read_bytes())
    async def test_missing_speed_staged_and_model_confirmation_cannot_authorize(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[
            {'edit_operation':'set_speed','edge_ids':['east']}, {'speed_kmh':25,'user_confirmation':True}, {'speed_kmh':25}]))
        state=DialogueState('owner')
        question=await self.turn(engine,state,'使用路网 source，修改限速')
        self.assertIn('新的限速',question.messages[-1].text)
        self.assertEqual('collect',state.active_task.step_id)
        await self.turn(engine,state,'25公里每小时')
        self.assertEqual('collect',state.active_task.step_id)
        self.assertFalse(self.manager.calls)
        await self.turn(engine,state,'25公里每小时')
        self.assertEqual('confirm',state.active_task.step_id)
        self.assertFalse(self.manager.calls)
        await self.turn(engine,state,'取消')
        self.assertIsNone(state.active_task)
        self.assertFalse(self.manager.calls)
    async def test_query_chinese_name_does_not_submit_or_write(self):
        before = self.source.read_bytes()
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_query',[
            {'query_action':'road_details','road_name':'人民路-east'}]))
        state=DialogueState('owner')
        result=await self.turn(engine,state,'使用路网 source，查人民路-east')
        self.assertIn('east',result.messages[-1].text)
        self.assertIn('speed_kmh',result.messages[-1].text)
        self.assertEqual(before,self.source.read_bytes())
        self.assertFalse(self.manager.calls)
    async def test_source_changed_after_preview_does_not_publish(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[
            {'edit_operation':'delete_edges','edge_ids':['east']}]))
        state=DialogueState('owner')
        await self.turn(engine,state,'使用路网 source，删除 east')
        self.source.write_bytes(self.original+b'\n')
        result=await self.turn(engine,state,'确认')
        self.assertFalse((self.directory/'flow-result'/'manifest.json').exists())
        self.assertFalse(any(m.object and m.object.type=='job' for m in result.messages))
    async def test_focusing_another_network_invalidates_preview_and_resolved_ids(self):
        from backend.domain.messages import FocusedObject
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[
            {'edit_operation':'delete_edges','edge_ids':['east']}]))
        state=DialogueState('owner')
        await self.turn(engine,state,'使用路网 source，删除 east')
        await engine.handle_dialogue(state,UserMessage('owner',uuid4().hex,MessageType.OBJECT,
            object=FocusedObject(type='network',id='other')))
        self.assertIsNone(state.active_task.summary_fingerprint)
        self.assertNotIn('edge_ids',state.active_task.slots)
        self.assertEqual('collect',state.active_task.step_id)
        self.assertEqual('other',state.active_task.slots['network_id'])
    async def test_ambiguous_exact_name_can_select_all_but_fuzzy_name_cannot(self):
        import xml.etree.ElementTree as ET
        root=ET.parse(self.source).getroot()
        root.find("edge[@id='east']").set('name','同名路')
        root.find("edge[@id='west']").set('name','同名路')
        ET.ElementTree(root).write(self.source,encoding='utf-8',xml_declaration=True)
        for road_name in ('同名路','同名'):
            with self.subTest(name=road_name):
                engine=build_dialogue_engine(job_manager=self.manager,planner=Planner('network_edit',[
                    {'edit_operation':'set_speed','road_name':road_name,'speed_kmh':30}, {'scope_all':True}]))
                state=DialogueState('owner')
                reply=await self.turn(engine,state,'使用路网 source，修改同名道路')
                self.assertIn('请选择具体道路组',reply.messages[-1].text)
                await self.turn(engine,state,'全部匹配道路')
                if road_name=='同名路':
                    self.assertEqual('confirm',state.active_task.step_id)
                    self.assertEqual(['east','west'],state.active_task.payload['edge_ids'])
                else:
                    self.assertEqual('collect',state.active_task.step_id)
                    await self.turn(engine,state,'1')
                    self.assertEqual('confirm',state.active_task.step_id)
                    self.assertEqual(1,len(state.active_task.payload['edge_ids']))
                self.assertFalse(self.manager.calls)


if __name__=='__main__': unittest.main()
