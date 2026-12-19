"""Role contracts and authorization checks independent of external API availability."""
import unittest
from types import SimpleNamespace

from helpers import ROOT
from backend.plan.agent import supported
from backend.plan.decisions import AgentDecision, Analysis
from backend.plan.tools import available_tools, schedule


def decision(action, *tools, slot=None, question=None):
    return dict(action=action, steps=[dict(tool=t, depends_on=[]) for t in tools], slot=slot, question=question)


class AgentTests(unittest.TestCase):
    def test_dag_is_checked_before_execution(self):
        choices = {'summary', 'vehicle_total'}
        data = decision('analyze', 'vehicle_total', 'summary')
        data['steps'][0]['depends_on'] = ['summary']
        plan = AgentDecision(**data)
        self.assertEqual(['summary','vehicle_total'], [t for t,_ in schedule(plan, choices, set(), 2)])
        with self.assertRaises(ValueError):
            schedule(plan, choices, set(), 1)
        data['steps'][1]['depends_on'] = ['vehicle_total']
        with self.assertRaises(ValueError):
            schedule(AgentDecision(**data), choices, set(), 2)
        for action, tools in [('query',['summary']), ('inspect',['summary','summary']), ('query',['edge_usage'])]:
            with self.assertRaises(ValueError):
                schedule(AgentDecision(**decision(action,*tools)), choices, set(), 2)
        for action in ['submit','confirm','edit']:
            with self.assertRaises(ValueError):
                AgentDecision(**decision(action))

    def test_goal_keeps_quantity_and_omits_resource_uuid(self):
        from backend.plan.context_builder import user_goal
        msg = SimpleNamespace(text='车流27876c95-98da-464f-9a70-9898543918e6 增加50辆车')
        goal = user_goal(SimpleNamespace(pending_turn=SimpleNamespace(user_message=msg)))
        self.assertIn('50辆', goal)
        self.assertNotIn('27876c95', goal)

    def test_session_boundary(self):
        ref = dict(session_id='other', resource_id='network')
        task = SimpleNamespace(slots=dict(network_id='network'), resources=dict(source_network=ref))
        state = SimpleNamespace(active_task=task, current_session_id='current')
        self.assertFalse(available_tools(state))
        ref['session_id'] = 'current'
        self.assertEqual({'summary'}, available_tools(state))

    def test_reject_invented_numbers_or_actions(self):
        for claim in ['共40辆','已提交修改']:
            self.assertFalse(supported(Analysis(conclusion=claim,evidence=['vehicle_total']),{'vehicle_total':'共10辆'}))
