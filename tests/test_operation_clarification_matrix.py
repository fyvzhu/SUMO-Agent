"""Every registered query and edit: complete inputs and staged required fields."""
import json,unittest
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
import test_network_operations_flow as fixtures


QUERY_CASES=[('summary',{}),('search_roads',{'road_name':'人民路-east'}),('road_details',{'edge_ids':['east']}),
    ('search_junctions',{'junction_id':'n1'}),('lane_details',{'lane_ids':['east_0']}),
    ('connections',{'edge_ids':['east']}),('compare',{'other_network_id':'other'}),('validate',{})]

class OperationMatrixTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.OperationFlowTests.asyncSetUp(self)
        match = self.manager.matching_networks
        async def matching(owner, reference, session_id=None):
            if reference == 'other':
                return [{'id':'other','parameters':{}}]
            return await match(owner, reference, session_id)
        self.manager.matching_networks = matching
        original=self.manager.query_network
        async def query(owner,network_id,parameters,session_id=None):
            if parameters['operation']=='compare':
                result=await self.manager.runtime.invoke('network-query-skill',{'source_file':str(self.source),
                    'other_file':str(self.source),**parameters})
                return result.metadata['result']
            return await original(owner,network_id,parameters)
        self.manager.query_network=query
    async def turn(self,*args):return await fixtures.OperationFlowTests.turn(self,*args)
    async def test_all_query_operations_with_complete_parameters(self):
        manager=self.manager
        for operation,parameters in QUERY_CASES:
            with self.subTest(operation=operation):
                engine=build_dialogue_engine(job_manager=manager,planner=fixtures.Planner('network_query',[{'query_action':operation,**parameters}]))
                state=DialogueState('owner');reply=await self.turn(engine,state,'查询 source 和 other' if operation == 'compare' else '查询 source')
                self.assertIsNone(state.active_task)
                self.assertFalse(manager.calls)
                self.assertTrue(reply.messages[-1].text)
                self.assertNotIn('参数无效',reply.messages[-1].text)
                self.assertEqual(self.original,self.source.read_bytes())
    async def test_query_missing_target_and_generic_menu_continue_after_collection(self):
        cases=[('road_details',{}, {'edge_ids':['east']}),('lane_details',{}, {'lane_ids':['east_0']}),
            ('compare',{}, {'other_network_id':'other'})]
        for action,initial,followup in cases:
            engine=build_dialogue_engine(job_manager=self.manager,planner=fixtures.Planner('network_query',[
                {'query_action':action,**initial},followup]))
            state=DialogueState('owner');await self.turn(engine,state,'查询 source')
            self.assertEqual('collect',state.active_task.step_id)
            await self.turn(engine,state,'补充参数 other');self.assertIsNone(state.active_task)
        engine=build_dialogue_engine(job_manager=self.manager,planner=fixtures.Planner('network_query',[{}]))
        state=DialogueState('owner');reply=await self.turn(engine,state,'我想查询路网 source')
        self.assertIn('请选择需要查询的内容',reply.messages[-1].text)
        reply=await self.turn(engine,state,'1');self.assertIn('路网概况',reply.messages[-1].text)
    async def test_all_queries_collect_ambiguous_source_and_continue(self):
        from unittest.mock import AsyncMock
        self.manager.list_networks=AsyncMock(return_value=[{'id':'source','parameters':{}},{'id':'another','parameters':{}}])
        for action,parameters in QUERY_CASES:
            with self.subTest(action=action):
                engine=build_dialogue_engine(job_manager=self.manager,planner=fixtures.Planner('network_query',[
                    {'query_action':action,**parameters}]))
                state=DialogueState('owner');reply=await self.turn(engine,state,'查询对比 other' if action == 'compare' else '查询')
                self.assertIn('请选择需要操作的路网',reply.messages[-1].text)
                await self.turn(engine,state,'1');self.assertIsNone(state.active_task)
    async def test_all_eight_edits_collect_missing_fields_and_execute_after_confirmation(self):
        cases=[
            ('set_speed',[{}, {'edge_ids':['east']},{'speed_kmh':25}]),
            ('delete_edges',[{}, {'edge_ids':['east']}]),
            ('set_lane_count',[{}, {'edge_ids':['east']},{'num_lanes':3}]),
            ('set_permissions',[{}, {'lane_ids':['east_0']},{'disallow':['truck']}]),
            ('set_oneway',[{}, {'edge_ids':['east','east_reverse']},{'keep_edge_ids':['east']}]),
            ('set_connections',[{}, {'connections_json':json.dumps([{'from_edge':'east','to_edge':'north','action':'delete'}])},
                {'connections_json':json.dumps([{'from_lane':0,'to_lane':0}])}]),
            ('crop',[{}, {'crop_edge_ids':['east','north','west','south']}]),
            ('add_edge',[{}, {'new_edge_json':json.dumps({'from_junction':'n0','to_junction':'n2','name':'新路'})},
                {'new_edge_json':json.dumps({'id':'new_road','num_lanes':1,'speed_kmh':30,'geometry':'straight','bidirectional':True})}]),
        ]
        for i,(operation,stages) in enumerate(cases):
            with self.subTest(operation=operation):
                manager=fixtures.Manager(self.source,self.directory/('staged-'+str(i)))
                updates=[{'edit_operation':operation,**stages[0]},*stages[1:]]
                engine=build_dialogue_engine(job_manager=manager,planner=fixtures.Planner('network_edit',updates))
                state=DialogueState('owner')
                for index,_ in enumerate(stages):
                    reply=await self.turn(engine,state,'修改 source' if index==0 else '补充参数')
                    self.assertFalse(manager.calls)
                    self.assertEqual('confirm' if index==len(stages)-1 else 'collect',state.active_task.step_id)
                await self.turn(engine,state,'确认')
                self.assertTrue(manager.result.metadata['validated'])
                self.assertIsNone(state.active_task)
                self.assertEqual(self.original,self.source.read_bytes())

    async def test_nested_task_switches_resume_edit_then_generation_without_reusing_confirmation(self):
        from backend.plan.turn_plan import TurnPlan
        plans = iter([
            ('real_network_generation', {'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1}),
            ('network_edit', {'network_id':'source','edit_operation':'set_speed','edge_ids':['east'],'speed_kmh':25}),
            ('network_query', {'network_id':'source','query_action':'summary'}),
        ])
        class Planner:
            async def predict(self, state, **kwargs):
                flow, slots = next(plans)
                return TurnPlan.from_dict({'task':{'commands':[
                    {'command':'start_flow','flow':flow}, {'command':'set_slots','slots':slots}]},'chitchat':None})
        engine=build_dialogue_engine(job_manager=self.manager,planner=Planner())
        state=DialogueState('owner')
        await self.turn(engine,state,'生成路网')
        generation_id=state.active_task.task_id
        await self.turn(engine,state,'先修改 source 限速')
        edit_id=state.active_task.task_id
        self.assertEqual(1,len(state.paused_tasks))
        reply=await self.turn(engine,state,'先查询 source 整体概况')
        self.assertIn('继续刚才的路网修改','\n'.join(m.text or '' for m in reply.messages))
        self.assertEqual(edit_id,state.active_task.task_id)
        self.assertEqual('confirm',state.active_task.step_id)
        self.assertFalse(state.active_task.slots.get('user_confirmation'))
        self.assertFalse(self.manager.calls)
        reply=await self.turn(engine,state,'确认')
        self.assertTrue(self.manager.result.metadata['validated'])
        self.assertIn('继续刚才的路网生成','\n'.join(m.text or '' for m in reply.messages))
        self.assertEqual(generation_id,state.active_task.task_id)
        self.assertEqual(3,state.active_task.slots['nx'])
        self.assertEqual('confirm',state.active_task.step_id)
        self.assertFalse(state.active_task.slots.get('user_confirmation'))
        self.assertFalse(state.paused_tasks)
