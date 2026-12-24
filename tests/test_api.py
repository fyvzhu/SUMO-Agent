import copy
from unittest.mock import patch

import httpx

from helpers import JobCase
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.api.app import app
from backend.api.dependencies import get_dialogue_service, get_job_manager
from backend.domain.state import DialogueState
from backend.agent.dialogue import DialogueEngine
from backend.infrastructure import database
from backend.persistence.models.job_record import JobRecord
from agent_model import Model, reply
from backend.service.dialogue_service import DialogueService


class MemoryRepository:
    def __init__(self):
        self.states = {}
        self.saves = 0

    async def load(self, user_id):
        data = self.states.get(user_id)
        return DialogueState.from_dict(copy.deepcopy(data)) if data else DialogueState(user_id)

    async def save(self, state):
        self.states[state.user_id] = copy.deepcopy(state.to_dict())
        self.saves += 1


class ApiTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.repository = MemoryRepository()
        self.model = Model()
        self.service = DialogueService(self.repository, DialogueEngine(
            job_manager=self.manager, llm=self.model))
        overrides = app.dependency_overrides.copy()
        self.addCleanup(self.restore_overrides, overrides)
        app.dependency_overrides[get_dialogue_service] = lambda: self.service
        app.dependency_overrides[get_job_manager] = lambda: self.manager
        guard = patch.object(database, "init_db_engine", side_effect=AssertionError("lifespan started"))
        self.startup_guard = guard.start()
        self.addCleanup(guard.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(
            app=app, raise_app_exceptions=False), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    @staticmethod
    def restore_overrides(overrides):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)

    async def chat(self, text, message_id, *, owner="alice"):
        return await self.client.post("/api/chat", json={
            "user_id": owner, "message_id": message_id, "text": text})

    async def get(self, path, *, owner="alice"):
        params={"user_id": owner}
        if path.startswith(('/api/jobs','/api/networks')):
            params['session_id']=(await self.repository.load('alice')).current_session_id
        return await self.client.get(path, params=params)

    @staticmethod
    def text(response):
        return "\n".join(message["text"] or "" for message in response.json()["messages"])

    async def job_count(self):
        async with self.sessions() as session:
            return await session.scalar(select(func.count()).select_from(JobRecord))

    async def test_chat_schema_rejects_empty_both_long_text_and_unknown_object(self):
        invalid = [{}, {"text": ""}, {"text": "   "},
                   {"text": "hello", "object": {"type": "network", "id": "net"}},
                   {"text": "x" * 8001}, {"object": {"type": "unknown", "id": "x"}},
                   {"user_id": "   ", "text": "hello"}]
        for body in invalid:
            with self.subTest(body_kind=list(body), text_length=len(body.get("text", ""))):
                response = await self.client.post("/api/chat", json={"user_id": "alice", **body})
                self.assertEqual(422, response.status_code, response.text)
        self.assertFalse(self.model.calls)
        self.assertEqual(0, self.repository.saves)
        self.assertEqual(0, await self.job_count())

    async def test_database_errors_do_not_expose_credentials(self):
        secret = "mysql+aiomysql://private_user:secret_password@private-db/sumo_agent"
        error = SQLAlchemyError(f"connection failed: {secret}")
        for operation in ("load", "save"):
            for endpoint in ("chat", "history") if operation == "load" else ("chat",):
                with self.subTest(operation=operation, endpoint=endpoint):
                    if operation == "save":
                        self.model.queue.append(reply('test'))
                    with patch.object(self.repository, operation, side_effect=error):
                        response = (await self.chat("生成路网", f"db-{operation}")
                                    if endpoint == "chat" else await self.get("/api/chat/history"))
                    self.assertEqual(500, response.status_code)
                    for value in (secret, "private_user", "secret_password", "private-db"):
                        self.assertNotIn(value, response.text)
        self.assertEqual(0, await self.job_count())

    async def test_openapi_contains_only_current_api_and_no_avatar(self):
        response = await self.client.get("/openapi.json")
        self.assertEqual(200, response.status_code)
        schema = response.json()
        expected = {
            "/api/sessions": {"get","post"},
            "/api/netedit/open/{network_id}": {"post"},
            "/api/netedit/frame": {"post"},
            "/api/experiments/{resource_id}": {"post"},
            "/api/sessions/{session_id}": {"delete"},
            "/api/chat": {"post"}, "/api/chat/resume-job": {"post"}, "/api/chat/history": {"get"},
            "/api/uploads": {"post"},
            "/api/traffic": {"get","post"},
            "/api/traffic-inputs": {"get"},
            "/api/traffic-inputs/{input_id}/file": {"get"},
            "/api/jobs": {"get"}, "/api/jobs/{job_id}": {"get"},
            "/api/jobs/{job_id}/cancel": {"post"}, "/api/networks": {"get"},
            "/api/networks/{network_id}": {"get"},
            "/api/networks/{network_id}/query": {"post"},
            "/api/networks/{network_id}/visualization": {"post"},
            "/api/networks/{network_id}/view-bundle": {"get"},
            "/api/networks/{network_id}/artifacts/{kind}": {"get"}, "/health": {"get"},
        }
        self.assertEqual(set(expected), set(schema["paths"]))
        for path, methods in expected.items():
            self.assertEqual(methods, set(schema["paths"][path]))
        self.assertNotIn("avatar", response.text.lower())
        self.assertEqual(["network", "job", "demand", "demand_input", "region_input"], schema["components"]["schemas"]["ChatObject"]["properties"]["type"]["enum"])
        self.startup_guard.assert_not_called()
