"""Reuse native edit fixtures to exercise production query/edit dialogue flows."""
import unittest
from uuid import uuid4
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState
from backend.agent.dialogue import DialogueEngine
from agent_model import Model, select, reply
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.runtime import SkillRuntime
import test_network_edit as edit_fixtures
from helpers import ROOT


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


class OperationToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Existing SUMO fixture builder, not another copy of road generation.
        await edit_fixtures.NetworkEditTests.asyncSetUp(self)
        self.manager = Manager(self.source, self.directory)
    async def turn(self, engine, state, text):
        result = await engine.handle_dialogue(state,UserMessage(state.user_id,uuid4().hex,MessageType.TEXT,text=text))
        return result

    async def test_all_eight_operations_confirm_then_invoke_registered_skill(self):
        cases = [
            {'edit_operation':'set_speed','road_name':'人民路-east','speed_kmh':30},
            {'edit_operation':'delete_edges','edge_ids':['east']},
            {'edit_operation':'set_lane_count','edge_ids':['east'],'num_lanes':1},
            {'edit_operation':'set_permissions','lane_ids':['east_0'],'disallow':['truck']},
            {'edit_operation':'set_oneway','edge_ids':['east','east_reverse'],'keep_edge_ids':['east']},
            {'edit_operation':'set_connections','connections_json':[{'from_edge':'east','to_edge':'north','from_lane':0,'to_lane':0,'action':'delete'}]},
            {'edit_operation':'crop','crop_edge_ids':['east','north','west','south']},
            {'edit_operation':'add_edge','new_edge_json':{'id':'diagonal','from_junction':'n0','to_junction':'n2','num_lanes':1,'speed_kmh':30,'name':'新增道路','geometry':'straight','bidirectional':True}},
        ]
        for i, updates in enumerate(cases):
            with self.subTest(operation=updates['edit_operation']):
                self.manager = Manager(self.source, self.directory/str(i))
                model = Model()
                model.queue.extend([*select('network-edit-skill',updates.pop('edit_operation')),
                                    ('update_task',dict(network_id='source', **updates)),
                                    ('set_output',dict(mode='default')), ('validate_task',{}),
                                    reply('确认该次变更？','request_confirmation'),
                                    ('submit_task',{}),reply('已提交修改')])
                engine = DialogueEngine(job_manager=self.manager,llm=model)
                state = DialogueState('owner')
                preview = await self.turn(engine,state,'使用路网 source，修改路网，默认目录')
                self.assertEqual('confirm',preview.messages[0].interaction['kind'])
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

    async def test_read_query(self):
        model = Model()
        model.queue.extend([*select('network-query-skill','summary'),
                            ('update_task',dict(network_id='source')),
                            ('run_query',{}),reply('模型原文')])
        state=DialogueState('owner')
        result=await self.turn(DialogueEngine(self.manager,llm=model),state,'查询 source')
        self.assertEqual(result.messages[0].text,'模型原文')
        self.assertFalse(self.manager.calls)
        self.assertIsNone(state.active_task)
