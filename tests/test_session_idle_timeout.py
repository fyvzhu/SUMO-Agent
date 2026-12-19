"""E_Agent sliding idle timeout, including explicit-session browser requests."""
import unittest
from unittest.mock import patch
from backend.domain.state import DialogueState
from backend.domain.contexts import TaskContext
from backend.domain.messages import UserMessage, MessageType, FocusedObject
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan


class Planner:
    async def predict(self, state, **kwargs):
        return TurnPlan.from_dict({'task':{'commands':[{'command':'start_flow','flow':'real_network_generation'}]},'chitchat':None})


class IdleTimeoutTests(unittest.IsolatedAsyncioTestCase):
    def state(self):
        state=DialogueState('alice');state.new_session()
        state.active_task=TaskContext('real_network_generation','choose_type')
        state.paused_tasks=[TaskContext('network_edit','collect')]
        state.focused_object=FocusedObject(id='old-network',type='network')
        state.begin_turn(UserMessage('alice','old',MessageType.TEXT,text='old history'))
        state.commit_turn();state._snapshot_session()
        return state

    def test_six_calendar_months_including_short_february(self):
        from backend.task.flow.lifecycle import expired
        from datetime import datetime
        session = self.state().current_session()
        for year, day in ((2023,29),(2024,28)):
            session.last_activity_at = datetime(year,8,31,11,5,30).timestamp()
            deadline = datetime(year+1,2,day,11,5,30).timestamp()
            self.assertFalse(expired(session, deadline))
            self.assertTrue(expired(session, deadline+0.01))
            session.closed_at = deadline-100
            self.assertTrue(expired(session, deadline-50))
            session.closed_at = None

    def test_selecting_sessions_does_not_renew_idle_timeout(self):
        state=self.state();session=state.current_session();session.last_activity_at=100
        with patch('backend.domain.state.time.time',return_value=5000):
            state.select_session(session.session_id)
        self.assertEqual(100,session.last_activity_at)

    async def test_explicit_session_expiry_clears_tasks_and_returns_new_session(self):
        for gap in (185*86400,365*86400):
            with self.subTest(gap=gap):
                state=self.state();old=state.current_session();old.last_activity_at=1_800_000_000-gap
                engine=build_dialogue_engine(planner=Planner())
                with patch('backend.engine.dialogue_engine.time.time',return_value=1_800_000_000):
                    reply=await engine.handle_dialogue(state,UserMessage('alice','new',MessageType.TEXT,text='生成路网',session_id=old.session_id))
                self.assertNotEqual(old.session_id,state.current_session_id)
                self.assertEqual(state.current_session_id,reply.session_id)
                self.assertEqual(1_800_000_000,old.closed_at)
                self.assertEqual({},old.context)
                self.assertFalse(state.paused_tasks);self.assertIsNone(state.focused_object)
                self.assertEqual('old history',old.turns[0].user_message.text)
                self.assertNotIn('放一放',''.join(m.text or '' for m in reply.messages))
                state.select_session(old.session_id)
                self.assertIsNone(state.active_task,'An expired snapshot must never revive its tasks')

    async def test_idle_threshold_and_sliding_renewal_preserve_original_behavior(self):
        for gap in (1800,3600,7200,604800,180*86400):
            with self.subTest(gap=gap):
                state=self.state();session=state.current_session();session.last_activity_at=1_800_000_000-gap
                engine=build_dialogue_engine(planner=Planner())
                with patch('backend.engine.dialogue_engine.time.time',return_value=1_800_000_000):
                    await engine.handle_dialogue(state,UserMessage('alice','active',MessageType.TEXT,text='生成路网',session_id=session.session_id))
                self.assertEqual(session.session_id,state.current_session_id)
                self.assertEqual(1_800_000_000,session.last_activity_at)
                self.assertEqual(1,len(state.paused_tasks))
                with patch('backend.engine.dialogue_engine.time.time',return_value=1_800_001_800):
                    await engine.handle_dialogue(state,UserMessage('alice','active-again',MessageType.TEXT,text='生成路网',session_id=session.session_id))
                self.assertEqual(session.session_id,state.current_session_id)
                self.assertEqual(1_800_001_800,session.last_activity_at)
