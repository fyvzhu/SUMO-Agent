import asyncio
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import delete, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.persistence.models.base import Base
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.persistence.models.job_record import JobRecord
from backend.persistence.models.network_record import NetworkRecord
from backend.simulation import NetworkJobManager


def test_database_url():
    """Never fall back to application configuration or expose credentials."""
    raw = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not raw:
        raise unittest.SkipTest("TEST_DATABASE_URL not configured; MySQL integration skipped")
    try:
        url = make_url(raw)
        valid = (url.drivername == "mysql+aiomysql" and url.database is not None
                 and re.fullmatch(r"sumo_agent_test_[A-Za-z0-9_]+", url.database)
                 and set(url.query) <= {"charset"})
    except Exception:
        valid = False
    if not valid:
        raise unittest.SkipTest("TEST_DATABASE_URL requires mysql+aiomysql and sumo_agent_test_ database prefix")
    return url


class FakeRuntime:
    def __init__(self, mode="success"):
        self.mode = mode
        self.calls = 0
        self.started = asyncio.Event()
        self.exited = asyncio.Event()

    async def invoke(self, skill_name, parameters, output_dir, *, cancel_event, progress, **options):
        self.calls += 1
        self.started.set()
        try:
            await progress("generating")
            if self.mode == "hold":
                await cancel_event.wait()
                raise asyncio.CancelledError()
            if self.mode == "failure":
                raise RuntimeError(f"conversion failed at {output_dir / 'secret.xml'}")
            metadata = {"nodes": 2, "edges": 1, "tls_count": 0,
                        "bbox": [1, 2, 3, 4], "validated": self.mode != "unvalidated",
                        "netconvert_binary": str(output_dir / "secret.exe"),
                        "unknown": "private"}
            metadata['background']={'status':'empty','shape_count':0,'sumo_load':'pass'}
            contents = {
                "network": '<net><junction id="a"/><junction id="b"/><edge id="e" from="a" to="b"><lane speed="10" length="20"/></edge></net>',
                "osm": '<osm><node id="1"/><node id="2"/><way id="3"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/></way></osm>',
                "poly": '<additional/>',
                "metadata": json.dumps(metadata),
                "log": f"netconvert --output-file {output_dir / 'private.net.xml'}\n",
            }
            artifacts = {}
            for kind, content in contents.items():
                path = output_dir / f"{kind}.{'json' if kind == 'metadata' else 'xml'}"
                path.write_text(content, encoding="utf-8")
                artifacts[kind] = path
            if self.mode == "escape":
                outside = output_dir.parent / "outside.xml"
                outside.write_text("private", encoding="utf-8")
                artifacts["network"] = outside
            return SimpleNamespace(artifacts=artifacts, metadata=metadata)
        finally:
            self.exited.set()


class JobCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = test_database_url()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = create_async_engine(url, pool_pre_ping=True)
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            # Worker startup/shutdown updates every unfinished row: require empty tables.
            for table in Base.metadata.sorted_tables:
                if (await connection.execute(select(table).limit(1))).first() is not None:
                    self.skipTest("Dedicated MySQL test database must be empty; existing rows left untouched")
        self.created_rows = set()
        tracked = {JobRecord: "id", NetworkRecord: "id", DialogueStateRecord: "user_id"}

        class TestSession(Session):
            pass

        def remember_flushed(session, context):
            pending = session.info.setdefault("test_created_rows", set())
            for row in session.new:
                if type(row) in tracked:
                    pending.add((type(row), getattr(row, tracked[type(row)])))

        def remember_committed(session):
            self.created_rows.update(session.info.pop("test_created_rows", set()))

        def forget_rolled_back(session):
            session.info.pop("test_created_rows", None)

        event.listen(TestSession, "after_flush", remember_flushed)
        event.listen(TestSession, "after_commit", remember_committed)
        event.listen(TestSession, "after_rollback", forget_rolled_back)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False,
                                          sync_session_class=TestSession)
        self.addAsyncCleanup(self.clean_created_rows)
        self.runtime = FakeRuntime()
        self.manager = NetworkJobManager(self.sessions, self.root / "workspace", self.runtime)
        self.addAsyncCleanup(self.close_manager)
        await self.manager.start()

    async def close_manager(self):
        await self.manager.close()

    async def clean_created_rows(self):
        async with self.engine.begin() as connection:
            for model, key in ((NetworkRecord, "id"), (JobRecord, "id"),
                               (DialogueStateRecord, "user_id")):
                ids = [identity for kind, identity in self.created_rows if kind is model]
                if ids:
                    await connection.execute(delete(model).where(getattr(model, key).in_(ids)))

    async def submit(self, request="request", owner="alice", parameters=None, *, session_id):
        return await self.manager.submit_network(owner, parameters or {"location": "city"}, request, session_id=session_id)

    async def wait(self, job):
        task = self.manager._tasks.get(job["id"])
        if task:
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        return await self.manager.get_job("alice", job["id"])

    async def set_artifacts(self, network_id, artifacts):
        async with self.sessions() as session:
            network = await session.get(NetworkRecord, network_id)
            network.artifacts_json = json.dumps(artifacts)
            await session.commit()

    async def api(self, method, path, *, owner="alice"):
        import httpx
        from fastapi import FastAPI
        from backend.api.dependencies import get_job_manager
        from backend.api.router.network_router import router

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_job_manager] = lambda: self.manager
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, params={"user_id": owner,"session_id":"session-a"})
