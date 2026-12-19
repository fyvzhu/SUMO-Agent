"""Canonical identity must be used at HTTP, domain and persistence boundaries."""
import inspect
import json
import unittest

import httpx
from fastapi import Depends, FastAPI
from pydantic import ValidationError

from backend.api.identity import UserIdentityRequest, validated_owner
from backend.api.schema import ChatRequest
from backend.domain.messages import MessageType, ProcessResult, UserMessage
from backend.domain.state import DialogueState
from backend.model.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key


class CanonicalIdentityTests(unittest.IsolatedAsyncioTestCase):
    def test_json_accepts_only_the_canonical_user_field(self):
        self.assertEqual('alice', UserIdentityRequest(user_id=' alice ').user_id)
        for payload in ({'sender_id': 'alice'}, {'user_id': 'alice', 'sender_id': 'alice'}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                UserIdentityRequest.model_validate(payload)
        self.assertEqual('alice', ChatRequest(user_id='alice', text='hello').user_id)

    async def test_query_identity_does_not_accept_a_renamed_client_field(self):
        app = FastAPI()

        @app.get('/identity')
        async def identity(user_id=Depends(validated_owner)):
            return {'user_id': user_id}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            accepted = await client.get('/identity', params={'user_id': ' alice '})
            self.assertEqual(200, accepted.status_code)
            self.assertEqual({'user_id': 'alice'}, accepted.json())
            rejected = await client.get('/identity', params={'sender_id': 'alice'})
            self.assertEqual(422, rejected.status_code)

    async def test_upload_uses_required_canonical_identity(self):
        from backend.api.dependencies import get_dialogue_service
        from backend.api.router.upload_router import router

        class Service:
            async def handle_upload(self, user_id, task_id, message_id, data, filename, session_id):
                return ProcessResult(user_id=user_id, message_id=message_id, messages=[], session_id=session_id)

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_dialogue_service] = Service
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            data = {'task_id': 't1', 'message_id': 'm1', 'session_id': 's1'}
            rejected = await client.post('/api/uploads', data={**data, 'sender_id': 'alice'}, files={'file': ('x.csv', b'a,b\n1,2\n')})
            self.assertEqual(422, rejected.status_code)
            accepted = await client.post('/api/uploads', data={**data, 'user_id': ' alice '}, files={'file': ('x.csv', b'a,b\n1,2\n')})
            self.assertEqual(200, accepted.status_code, accepted.text)
            self.assertEqual('alice', accepted.json()['user_id'])
            self.assertNotIn('sender_id', accepted.json())

    def test_domain_serialization_and_orm_use_the_same_identity_name(self):
        self.assertIn('user_id', inspect.signature(UserMessage).parameters)
        self.assertIn('user_id', inspect.signature(DialogueState).parameters)
        message = UserMessage(user_id='Alice', message_id='m1', type=MessageType.TEXT, text='hello')
        state = DialogueState(user_id='Alice')
        state.new_session()
        state.begin_turn(message)
        state.commit_turn()
        document = state.to_dict()
        self.assertEqual('Alice', document['user_id'])
        self.assertEqual('Alice', document['sessions'][0]['turns'][0]['user_message']['user_id'])
        self.assertNotIn('sender_id', json.dumps(document))
        self.assertEqual(document, DialogueState.from_dict(document).to_dict())
        self.assertEqual(['user_id', 'state_json'], list(DialogueStateRecord.__table__.columns.keys()))
        self.assertNotEqual(owner_key('Alice'), owner_key('alice'))


if __name__ == '__main__':
    unittest.main()
