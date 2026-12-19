"""Regression for filename queries, clicking a pending query and bad identifiers."""
import json,tempfile,unittest
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
from backend.domain.state import DialogueState
from backend.domain.messages import UserMessage,MessageType,FocusedObject
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan
from backend.simulation.network_operations import NetworkOperations
from backend.simulation.resources import network_view
from backend.skill_runtime.runtime import SkillRuntime
from helpers import ROOT


class Plans:
    def __init__(self,*updates):self.updates=list(updates)
    async def predict(self,state,**kwargs):
        commands=[] if state.active_task and state.active_task.flow_id=='network_query' else [{'command':'start_flow','flow':'network_query'}]
        commands.append({'command':'set_slots','slots':self.updates.pop(0)})
        return TurnPlan.from_dict({'task':{'commands':commands},'chitchat':None})


class OwnedNetworks(NetworkOperations):
    def __init__(self,path):
        self.path=path;self.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills')
        self.record=network_view(SimpleNamespace(id='owned-id',job_id='job',status='SUCCESS',
            artifacts_json=json.dumps({'network':path.name}),parameters_json='{}',metadata_json='{}',
            created_at=datetime.now(),updated_at=datetime.now()))
    async def list_networks(self,owner_id,session_id=None):return [self.record] if owner_id=='owner' else []
    async def get_network(self,owner_id,network_id,session_id=None):
        return self.record if owner_id=='owner' and network_id=='owned-id' else None
    async def artifact(self,owner_id,network_id,kind,session_id=None):
        return self.path if owner_id=='owner' and network_id=='owned-id' and kind=='network' else None


class ResourceIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'simplified_network_20261214_094509_617188.net.xml'
        self.path.write_text('<net><junction id="A0" x="0" y="0"/><junction id="B0" x="100" y="0"/>'
            '<edge id="A0B0" from="A0" to="B0"><lane id="A0B0_0" index="0" speed="10" length="100" shape="0,0 100,0"/></edge>'
            '<edge id=":A0_3" function="internal"><lane id=":A0_3_0" index="0" speed="5" length="10" shape="0,0 1,1"/></edge></net>',encoding='utf-8')
        self.manager=OwnedNetworks(self.path)
    async def turn(self,engine,state,text):
        return await engine.handle_dialogue(state,UserMessage('owner',uuid4().hex,MessageType.TEXT,text=text))
    async def test_filename_and_edge_query_executes_without_clarification(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Plans(
            {'network_id':self.path.name,'query_action':'road_details','edge_ids':['A0B0']}))
        state=DialogueState('owner');reply=await self.turn(engine,state,f'查询 {self.path.name} 中A0B0的限速')
        self.assertIn('36',reply.messages[-1].text)
        self.assertIsNone(state.active_task)
    async def test_clicking_same_resource_retains_pending_query_target(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Plans(
            {'query_action':'road_details','edge_ids':['A0B0']}))
        state=DialogueState('owner')
        from backend.domain.contexts import TaskContext
        state.active_task=TaskContext('network_query','collect',slots={'query_action':'road_details','edge_ids':['A0B0']})
        reply=await engine.handle_dialogue(state,UserMessage('owner',uuid4().hex,MessageType.OBJECT,object=FocusedObject(id='owned-id',type='network')))
        self.assertIn('36',reply.messages[-1].text)
        self.assertIsNone(state.active_task)
    async def test_unknown_edge_is_explained_with_real_ids_and_can_continue(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Plans(
            {'network_id':'owned-id','query_action':'road_details','edge_ids':['A0_3']}, {'edge_ids':['A0B0']}))
        state=DialogueState('owner')
        reply=await self.turn(engine,state,'查询 owned-id A0_3限速')
        text=reply.messages[-1].text
        self.assertIn('A0_3',text);self.assertIn('A0B0',text)
        self.assertNotIn('严格布尔值',text)
        reply=await self.turn(engine,state,'查询A0B0')
        self.assertIn('36',reply.messages[-1].text)
    async def test_lane_identifier_queried_as_road_details_is_handled(self):
        engine=build_dialogue_engine(job_manager=self.manager,planner=Plans(
            {'network_id':'owned-id','query_action':'road_details','lane_ids':['A0B0_0']}))
        reply=await self.turn(engine,DialogueState('owner'),'查 owned-id 车道限速')
        self.assertIn('36',reply.messages[-1].text)
    def test_resource_view_exposes_exact_output_filename(self):
        self.assertEqual(self.path.name,self.manager.record.get('filename'))
    async def test_exact_filename_and_explicit_custom_name_both_resolve(self):
        self.manager.record['parameters']['network_name']='我的测试路网'
        for slots in ({'network_reference':self.path.name},{'network_name':'我的测试路网'}):
            engine=build_dialogue_engine(job_manager=self.manager,planner=Plans({**slots,'query_action':'road_details','edge_ids':['A0B0']}))
            reply=await self.turn(engine,DialogueState('owner'),'查询路网 '+next(iter(slots.values())))
            self.assertIn('36',reply.messages[-1].text)
    async def test_ambiguous_custom_name_asks_once_and_never_selects_arbitrarily(self):
        from unittest.mock import AsyncMock
        self.manager.record['parameters']['network_name']='同名路网'
        other={**self.manager.record,'id':'other-id','filename':'other.net.xml'}
        self.manager.list_networks=AsyncMock(return_value=[self.manager.record,other])
        engine=build_dialogue_engine(job_manager=self.manager,planner=Plans(
            {'network_reference':'同名路网','query_action':'road_details','edge_ids':['A0B0']}))
        state=DialogueState('owner');reply=await self.turn(engine,state,'查询同名路网')
        self.assertIn('多个同名路网',reply.messages[-1].text)
        self.assertEqual('collect',state.active_task.step_id)
    async def test_filename_lookup_is_owner_bound_and_does_not_accept_paths(self):
        self.assertEqual([],await self.manager.matching_networks('stranger',self.path.name))
        self.assertEqual([],await self.manager.matching_networks('owner',str(self.path)))
    def test_switching_reference_kind_invalidates_old_source_targets(self):
        from backend.task.flow.operations_policy import OperationsPolicy
        from backend.domain.contexts import TaskContext
        state=DialogueState('owner',active_task=TaskContext('network_edit','confirm',slots={
            'network_id':'first-id','_network_aliases':['first-id','first.net.xml'],
            'edge_ids':['old-edge'],'keep_edge_ids':['old-edge']}))
        OperationsPolicy().apply_updates(state,None,{'network_reference':'other.net.xml'},None,None)
        self.assertNotIn('edge_ids',state.active_task.slots)
        self.assertNotIn('keep_edge_ids',state.active_task.slots)
