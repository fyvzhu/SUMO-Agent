"""Session working state, replay, owned history and default output isolation."""
import unittest,tempfile
from pathlib import Path
from backend.domain.state import DialogueState
from backend.domain.contexts import TaskContext
from backend.domain.messages import FocusedObject
from backend.simulation.output_paths import OutputStore
from backend.simulation.resources import owner_key


class SessionStateTests(unittest.TestCase):
    def test_stable_session_labels_capacity_without_reuse(self):
        from unittest.mock import patch
        self.enterContext(patch("backend.domain.state.time.time",return_value=1800000000.0))
        state=DialogueState("alice")
        sessions=[state.new_session() for _ in range(100)]
        self.assertEqual("session_100",sessions[-1].label)
        with self.assertRaisesRegex(ValueError,"100"):
            state.new_session()
        with self.assertRaisesRegex(ValueError,"100"):
            state.expire_session(10000)
        state.delete_session(sessions[2].session_id)
        new=state.new_session()
        self.assertEqual("session_101",new.label)
        self.assertNotEqual(sessions[2].session_id,new.session_id)
        self.assertNotEqual(sessions[2].output_folder,new.output_folder)
        self.assertEqual([],new.turns)
        state=DialogueState.from_dict(state.to_dict())
        self.assertEqual(new.output_folder,state.current_session().output_folder)
        self.assertEqual("session_004",state.sessions[2].label)

    def test_existing_session_numbering_is_stable_across_deletion(self):
        state=DialogueState("alice")
        state.new_session()
        state.new_session()
        old=state.to_dict()
        old.pop('last_session_number', None)
        for s in old['sessions']:
            s.pop('number')
        state=DialogueState.from_dict(old)
        state.delete_session(state.sessions[0].session_id)
        self.assertEqual('session_002',state.current_session().label)
        self.assertEqual('session_003',state.new_session().label)

    def test_number_survives_highest_deletion_and_activity_order(self):
        state = DialogueState('alice')
        a, b, c = [state.new_session() for _ in range(3)]
        a.last_activity_at = b.last_activity_at + 2
        state.delete_session(c.session_id)
        self.assertEqual(state.current_session_id, a.session_id)
        state = DialogueState.from_dict(state.to_dict())
        self.assertEqual(state.new_session().label, 'session_004')
        self.assertEqual(DialogueState('bob').new_session().label, 'session_001')

    def test_existing_output_high_water_mark_is_owner_scoped(self):
        with tempfile.TemporaryDirectory() as root:
            store = OutputStore(Path(root))
            store.allocate('alice','session_999_20261217_130000_123456')
            store.allocate('alice','session_1234_invalid')
            store.allocate('bob','session_1001_20261217_130000_123456')
            state = DialogueState('alice', last_session_number=store.highest_session_number('alice'))
            self.assertEqual(state.new_session().label, 'session_1000')

    def test_deleting_active_session_restores_only_surviving_context(self):
        state=DialogueState('alice');a=state.new_session()
        state.active_task=TaskContext('real_network_generation','collect_ny',slots={'nx':3})
        b=state.new_session();state.active_task=TaskContext('network_query','collect')
        state.delete_session(b.session_id)
        self.assertEqual(a.session_id,state.current_session_id)
        self.assertEqual({'nx':3},state.active_task.slots)
        with self.assertRaises(ValueError):state.select_session(b.session_id)
        state.delete_session(a.session_id)
        self.assertEqual(1,len(state.sessions));self.assertIsNone(state.active_task)
        self.assertNotIn(state.current_session_id,(a.session_id,b.session_id))
    def test_new_session_is_empty_and_switch_restores_original_tasks(self):
        state=DialogueState('alice');first=state.new_session()
        state.active_task=TaskContext('real_network_generation','choose_type',slots={'network_type':'real'})
        state.paused_tasks=[TaskContext('network_query','collect')]
        state.focused_object=FocusedObject(id='net',type='network')
        second=state.new_session()
        self.assertNotEqual(first.session_id,second.session_id)
        self.assertIsNone(state.active_task);self.assertFalse(state.paused_tasks);self.assertIsNone(state.focused_object)
        restored=DialogueState.from_dict(state.to_dict());restored.select_session(first.session_id)
        self.assertEqual('real_network_generation',restored.active_task.flow_id)
        self.assertEqual('net',restored.focused_object.id)
        restored.select_session(second.session_id);self.assertIsNone(restored.active_task)
        with self.assertRaises(ValueError):restored.select_session('foreign-session')
    def test_session_output_paths_are_distinct_and_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            store=OutputStore(Path(directory))
            first=store.allocate('alice',session_id='session-one')
            second=store.allocate('alice',session_id='session-two')
            self.assertEqual('session-one',first.parent.name);self.assertEqual(first.parent.parent,second.parent.parent)
            self.assertEqual(first,store.resolve(owner_key('alice'),'net',str(first)))
            with self.assertRaises(TypeError):store.allocate('alice')
            for value in ('../outside','/absolute','a/b'):
                with self.assertRaises(ValueError):store.allocate('alice',session_id=value)
