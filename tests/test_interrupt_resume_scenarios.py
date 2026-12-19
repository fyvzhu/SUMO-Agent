"""Three distinct interrupted tasks, using existing native Flow/Skill fixtures."""
import unittest
import test_network_operations_flow as fixtures
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan


class ScriptedPlanner:
    def __init__(self, decisions): self.decisions=iter(decisions)
    async def predict(self,state,**kwargs):
        flow,slots=next(self.decisions)
        commands=([{'command':'start_flow','flow':flow}] if flow else [])
        if slots:commands.append({'command':'set_slots','slots':slots})
        return TurnPlan.from_dict({'task':{'commands':commands},'chitchat':None})


class ResumeScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self): await fixtures.OperationFlowTests.asyncSetUp(self)
    async def turn(self,*args):return await fixtures.OperationFlowTests.turn(self,*args)
    async def test_three_distinct_tasks_preserve_parameters_and_resume_with_guidance(self):
        cases=[
            ('grid_collection','real_network_generation',{'network_type':'simplified','nx':3},
                {'query_action':'summary'},'路网生成','collect_ny'),
            ('real_confirmation','real_network_generation',{'network_type':'real','area_mode':'bbox','bbox':[116.39,39.89,116.4,39.9]},
                {'query_action':'lane_details','lane_ids':['east_0']},'路网生成','confirm'),
            ('lane_edit_collection','network_edit',{'network_id':'source','edit_operation':'set_lane_count','edge_ids':['east']},
                {'query_action':'connections','edge_ids':['east']},'路网修改','collect'),
        ]
        for label,flow,slots,query,resumed,step in cases:
            with self.subTest(scenario=label):
                engine=build_dialogue_engine(job_manager=self.manager,
                    planner=ScriptedPlanner([(flow,slots),('network_query',dict(network_id='source',**query))]))
                state=DialogueState('owner')
                await self.turn(engine,state,'原始任务 source');task_id=state.active_task.task_id
                reply=await self.turn(engine,state,'先查询路网 source')
                self.assertIn('继续刚才的'+resumed,'\n'.join(m.text or '' for m in reply.messages))
                self.assertEqual(task_id,state.active_task.task_id)
                self.assertEqual(step,state.active_task.step_id)
                self.assertFalse(state.paused_tasks);self.assertFalse(self.manager.calls)
                for key,value in slots.items():self.assertEqual(value,state.active_task.slots[key])
                self.assertFalse(state.active_task.slots.get('user_confirmation'))
