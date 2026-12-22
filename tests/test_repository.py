import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.state import DialogueState
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
from backend.simulation.resources import owner_key


class DialogueStateRepositoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = AsyncMock(spec=AsyncSession)
        self.result = Mock()
        self.result.scalar_one_or_none.return_value = None
        self.session.execute.return_value = self.result
        self.repository = DialogueStateRepository(self.session)

    async def test_load_queries_hashed_owner_key_and_keeps_case_distinct(self):
        keys = []
        for sender in ("Alice", "alice"):
            state = await self.repository.load(sender)
            self.assertEqual(sender, state.user_id)
            self.assertEqual([], state.sessions)
            statement = self.session.execute.await_args.args[0]
            compiled = statement.compile(dialect=mysql.dialect())
            expected = hashlib.sha256(sender.encode("utf-8")).hexdigest()
            self.assertEqual(expected, owner_key(sender))
            self.assertEqual([expected], list(compiled.params.values()))
            self.assertIn("dialogue_states.user_id = %s", str(compiled))
            self.assertNotIn(sender, str(compiled))
            keys.append(expected)
        self.assertNotEqual(*keys)
        self.assertEqual(2, self.session.execute.await_count)
        self.session.commit.assert_not_awaited()

    async def test_load_round_trips_state_json_with_matching_owner(self):
        expected = DialogueState(user_id="Alice")
        expected.start_session()
        self.result.scalar_one_or_none.return_value = DialogueStateRecord(
            user_id=owner_key("Alice"), state_json=json.dumps(expected.to_dict()))
        loaded = await self.repository.load("Alice")
        self.assertEqual(expected.to_dict(), loaded.to_dict())
        self.session.commit.assert_not_awaited()

    async def test_load_rejects_state_json_belonging_to_other_owner(self):
        for wrong_owner in ("alice", "bob"):
            with self.subTest(wrong_owner=wrong_owner):
                self.result.scalar_one_or_none.return_value = DialogueStateRecord(
                    user_id=owner_key("Alice"),
                    state_json=json.dumps(DialogueState(user_id=wrong_owner).to_dict()))
                with self.assertRaisesRegex(ValueError, "归属不匹配"):
                    await self.repository.load("Alice")
        self.session.commit.assert_not_awaited()

    async def test_save_compiles_mysql_upsert_with_hashed_owner_binding(self):
        keys = []
        for sender in ("Alice", "alice"):
            state = DialogueState(user_id=sender)
            state.start_session()
            await self.repository.save(state)
            statement = self.session.execute.await_args.args[0]
            compiled = statement.compile(dialect=mysql.dialect())
            self.assertIn("INSERT INTO dialogue_state", str(compiled))
            self.assertIn("ON DUPLICATE KEY UPDATE state_json = VALUES(state_json)", str(compiled))
            expected = hashlib.sha256(sender.encode("utf-8")).hexdigest()
            self.assertEqual(expected, compiled.params["user_id"])
            self.assertEqual(state.to_dict(), json.loads(compiled.params["state_json"]))
            keys.append(compiled.params["user_id"])
        self.assertNotEqual(*keys)
        self.assertEqual(2, self.session.execute.await_count)
        self.assertEqual(2, self.session.commit.await_count)

    async def test_save_does_not_commit_when_execute_fails(self):
        self.session.execute.side_effect = RuntimeError("database unavailable")
        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            await self.repository.save(DialogueState(user_id="Alice"))
        self.session.commit.assert_not_awaited()
