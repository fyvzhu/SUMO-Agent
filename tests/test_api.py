import copy
from collections import deque
from unittest.mock import patch

import httpx

from helpers import JobCase
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.api.app import app
from backend.api.dependencies import get_dialogue_service, get_job_manager
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.infrastructure import database
from backend.model.job_record import JobRecord
from backend.plan.turn_plan import TurnPlan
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


class FakePlanner:
    def __init__(self):
        self.plans = deque()
        self.calls = 0

    async def predict(self, *args, **kwargs):
        self.calls += 1
        return TurnPlan.from_dict(self.plans.popleft())

    def task(self, slots, *, start=False):
        commands = [{"command": "start_flow", "flow": "real_network_generation"}] if start else []
        commands.append({"command": "set_slots", "slots": slots})
        self.plans.append({"task": {"commands": commands}})


class ApiTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.repository = MemoryRepository()
        self.planner = FakePlanner()
        self.service = DialogueService(self.repository, build_dialogue_engine(
            job_manager=self.manager, planner=self.planner))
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

    async def test_failed_download_retry_reuses_confirmation_and_is_idempotent(self):
        from backend.infrastructure.sumo.errors import NetworkStageError
        self.planner.task({'bbox':[116.39,39.89,116.41,39.91]},start=True)
        self.assertIn('请确认',self.text(await self.chat('下载真实路网','first')))
        with patch.object(self.runtime,'invoke',side_effect=NetworkStageError('download','test outage')):
            response=await self.chat('确认','confirmed')
            old=next(m['object']['id'] for m in response.json()['messages'] if m['object'])
            failed=await self.wait(await self.manager.get_job('alice',old))
        self.assertEqual(failed['status'],'FAILED')
        self.assertIn('重试',failed['notification'])
        # A model would otherwise start a fresh flow with no slots.
        self.planner.plans.append({'task':{'commands':[{'command':'start_flow','flow':'real_network_generation'}]}})
        retried=await self.chat('请重试','again')
        self.assertEqual(retried.status_code,200,retried.text)
        self.assertNotIn('请选择路网类型', self.text(retried))
        self.assertIn('已重新提交',self.text(retried))
        new=next(m['object']['id'] for m in retried.json()['messages'] if m['object'])
        self.assertNotEqual(old,new)
        done=await self.wait(await self.manager.get_job('alice',new))
        self.assertEqual(done['status'],'SUCCESS')
        self.assertNotIn('重试', done['notification'])
        self.assertEqual(failed['parameters'],done['parameters'])
        replay=await self.chat('请重试','again')
        self.assertEqual(retried.json()['messages'],replay.json()['messages'])
        self.assertIn('已成功',self.text(await self.chat('重试','third')))
        self.assertEqual(await self.job_count(),2)
        self.assertEqual(self.planner.calls,1)

    async def test_retry_does_not_duplicate_running_job_or_restart_canceled_job(self):
        self.runtime.mode='hold'
        self.planner.task({'bbox':[116.39,39.89,116.41,39.91]},start=True)
        await self.chat('下载', 'start')
        result=await self.chat('确认','confirm')
        job=next(m['object']['id'] for m in result.json()['messages'] if m['object'])
        self.assertIn('仍在处理',self.text(await self.chat('请重试一下','again')))
        await self.manager.cancel_job('alice',job,session_id=result.json()['session_id'])
        await self.wait(await self.manager.get_job('alice',job))
        self.assertIn('已取消',self.text(await self.chat('重新下载','canceled')))
        self.assertEqual(await self.job_count(),1)

    async def test_chat_schema_rejects_empty_both_long_text_and_unknown_object(self):
        invalid = [{}, {"text": ""}, {"text": "   "},
                   {"text": "hello", "object": {"type": "network", "id": "net"}},
                   {"text": "x" * 8001}, {"object": {"type": "unknown", "id": "x"}},
                   {"user_id": "   ", "text": "hello"}]
        for body in invalid:
            with self.subTest(body_kind=list(body), text_length=len(body.get("text", ""))):
                response = await self.client.post("/api/chat", json={"user_id": "alice", **body})
                self.assertEqual(422, response.status_code, response.text)
        self.assertEqual(0, self.planner.calls)
        self.assertEqual(0, self.repository.saves)
        self.assertEqual(0, await self.job_count())

    async def test_get_history_empty_and_preserves_user_bot_messages_and_owner(self):
        response = await self.get("/api/chat/history")
        self.assertEqual(200, response.status_code)
        self.assertEqual({"user_id": "alice", "messages": []}, response.json())
        self.planner.task({"area_mode": "coordinate_radius"}, start=True)
        chat = await self.chat("生成路网", "history-1")
        self.assertEqual(200, chat.status_code, chat.text)
        history = await self.get("/api/chat/history")
        self.assertEqual(200, history.status_code)
        messages = history.json()["messages"]
        self.assertEqual(["user"] + ["bot"] * len(chat.json()["messages"]),
                         [message["role"] for message in messages])
        self.assertEqual("生成路网", messages[0]["text"])
        self.assertEqual([item["text"] for item in chat.json()["messages"]],
                         [item["text"] for item in messages[1:]])
        self.assertEqual(1, len({item["session_id"] for item in messages}))
        for owner in ("bob", "Alice"):
            other = await self.get("/api/chat/history", owner=owner)
            self.assertEqual(200, other.status_code)
            self.assertEqual([], other.json()["messages"])
        self.startup_guard.assert_not_called()

    async def test_collect_confirm_success_replay_downloads_and_owner_isolation(self):
        for index, (slots, prompt) in enumerate([
                ({"area_mode": "coordinate_radius"}, "经度"),
                ({"center_lon": 116.4, "center_lat": 39.9}, "半径"),
                ({"radius_km": 1}, "请确认")]):
            self.planner.task(slots, start=index == 0)
            response = await self.chat(["生成路网", "中心116.4,39.9", "1公里"][index], f"collect-{index}")
            self.assertEqual(200, response.status_code, response.text)
            self.assertIn(prompt, self.text(response))
            self.assertEqual(0, await self.job_count())
        state = await self.repository.load("alice")
        self.assertEqual("confirm", state.active_task.step_id)
        self.assertEqual(0, self.runtime.calls)
        confirmed = await self.chat("确认", "confirm-1")
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        obj = next(item["object"] for item in confirmed.json()["messages"] if item["object"])
        self.assertEqual("job", obj["type"])
        job = await self.manager.get_job("alice", obj["id"])
        self.assertIsNotNone(job)
        finished = await self.wait(job)
        self.assertEqual("SUCCESS", finished["status"])
        self.assertEqual(1, self.runtime.calls)
        self.assertEqual(1, await self.job_count())
        saves = self.repository.saves
        history_before = (await self.get("/api/chat/history")).json()
        replay = await self.chat("确认", "confirm-1")
        self.assertEqual(200, replay.status_code)
        self.assertEqual(confirmed.json(), replay.json())
        self.assertEqual(saves, self.repository.saves)
        self.assertEqual(history_before, (await self.get("/api/chat/history")).json())
        conflict = await self.chat("取消", "confirm-1")
        self.assertEqual(409, conflict.status_code, conflict.text)
        self.assertIn("message_id", conflict.json()["detail"])
        self.assertEqual(1, await self.job_count())
        self.assertEqual(1, self.runtime.calls)
        self.assertEqual(3, self.planner.calls)
        self.assertIsNone((await self.repository.load("alice")).active_task)
        network_id = finished["network_id"]
        paths = [f"/api/jobs/{job['id']}", f"/api/networks/{network_id}"]
        for path in paths:
            self.assertEqual(200, (await self.get(path)).status_code)
            for owner in ("bob", "Alice"):
                self.assertEqual(404, (await self.get(path, owner=owner)).status_code)
        self.assertEqual(1, len((await self.get("/api/jobs")).json()["jobs"]))
        self.assertEqual(1, len((await self.get("/api/networks")).json()["networks"]))
        for kind in ("network", "osm", "metadata", "log"):
            path = f"/api/networks/{network_id}/artifacts/{kind}"
            download = await self.get(path)
            self.assertEqual(200, download.status_code, download.text)
            self.assertIn("attachment", download.headers["content-disposition"])
            self.assertTrue(download.content)
            self.assertNotIn(str(self.root), download.text)
            if kind == "metadata":
                self.assertTrue(download.json()["validated"])
                self.assertNotIn("netconvert_binary", download.json())
                self.assertNotIn("unknown", download.json())
            elif kind == "network":
                self.assertIn("<net>", download.text)
            elif kind == "osm":
                self.assertIn("<osm>", download.text)
            for owner in ("bob", "Alice"):
                self.assertEqual(404, (await self.get(path, owner=owner)).status_code)
        for owner in ("bob", "Alice"):
            self.assertEqual([], (await self.get("/api/jobs", owner=owner)).json()["jobs"])
            self.assertEqual([], (await self.get("/api/networks", owner=owner)).json()["networks"])
            denied = await self.client.post(f"/api/jobs/{job['id']}/cancel", params={"user_id": owner,"session_id":state.current_session_id})
            self.assertEqual(404, denied.status_code)
        async with self.sessions() as session:
            row = await session.get(JobRecord, job["id"])
            self.assertEqual("SUCCESS", row.status)

    async def test_replay_draft_does_not_duplicate_turn_or_planner_call(self):
        self.planner.task({"area_mode": "coordinate_radius", "center_lon": 116.4, "center_lat": 39.9, "radius_km": 1}, start=True)
        first = await self.chat("生成路网", "draft-1")
        self.assertEqual(200, first.status_code, first.text)
        replay = await self.chat("生成路网", "draft-1")
        self.assertEqual(200, replay.status_code)
        self.assertEqual(first.json(), replay.json())
        self.assertEqual(1, self.planner.calls)
        self.assertEqual(1, self.repository.saves)
        self.assertEqual(1, len((await self.repository.load("alice")).current_session().turns))
        conflict = await self.chat("另一个请求", "draft-1")
        self.assertEqual(409, conflict.status_code)
        self.assertEqual(0, await self.job_count())

    async def test_cancel_at_confirmation_creates_no_job(self):
        self.planner.task({"area_mode": "coordinate_radius", "center_lon": 116.4, "center_lat": 39.9, "radius_km": 1}, start=True)
        draft = await self.chat("生成路网", "draft-cancel")
        self.assertEqual(200, draft.status_code, draft.text)
        self.assertIn("请确认", self.text(draft))
        canceled = await self.chat("取消", "cancel-1")
        self.assertEqual(200, canceled.status_code, canceled.text)
        self.assertIn("取消", self.text(canceled))
        self.assertIsNone((await self.repository.load("alice")).active_task)
        self.assertEqual(0, await self.job_count())
        self.assertEqual(0, self.runtime.calls)
        self.assertEqual(1, self.planner.calls)

    async def test_database_errors_do_not_expose_credentials(self):
        secret = "mysql+aiomysql://private_user:secret_password@private-db/sumo_agent"
        error = SQLAlchemyError(f"connection failed: {secret}")
        for operation in ("load", "save"):
            for endpoint in ("chat", "history") if operation == "load" else ("chat",):
                with self.subTest(operation=operation, endpoint=endpoint):
                    if operation == "save":
                        self.planner.task({"area_mode": "coordinate_radius"}, start=True)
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
