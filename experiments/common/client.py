"""Same HTTP contracts as the GUI, with JSON final responses instead of SSE."""

import asyncio
import time
from uuid import uuid4
from loguru import logger
from .schema import attachment


class Review(Exception):
    pass


class Client:
    def __init__(self, http, manager, folder, trace):
        self.http, self.manager, self.folder, self.trace = http, manager, folder, trace
        self.ids = {"user_id": "study-" + uuid4().hex[:14]}
        self.interaction = None

    async def open(self):
        data = (await self.http.post("/api/sessions", json=self.ids)).raise_for_status().json()
        self.ids["session_id"] = data["session_id"]
        self.trace.emit("session", **self.ids)

    async def send(self, message):
        attachments = []
        for file in message.files:
            path = attachment(self.folder, file)
            with path.open("rb") as stream:
                result = (
                    (
                        await self.http.post(
                            "/api/uploads",
                            data=self.ids,
                            files={"file": (path.name, stream, "application/octet-stream")},
                        )
                    )
                    .raise_for_status()
                    .json()
                )
            attachments.append({k: result[k] for k in ("type", "resource_id")})
        mid = uuid4().hex
        body = dict(
            **self.ids,
            message_id=mid,
            text=message.text,
            attachments=attachments,
            interaction_id=self.interaction
        )
        self.trace.emit("user", text=message.text, files=message.files, message_id=mid)
        result = (
            (await self.http.post("/api/chat", json=body, headers={"x-request-id": mid}))
            .raise_for_status()
            .json()
        )
        self.interaction = result.get("active_interaction_id")
        answer = result["messages"][-1]
        text = answer.get("text") or ""
        self.trace.emit("agent", text=text, interaction_id=self.interaction)
        obj = answer.get("object") or {}
        if (answer.get("interaction") or {}).get("kind") == "system_error":
            if obj.get("type") == "job":
                await self.wait_job(obj["id"])
            raise ValueError("模型回复不可用")
        if obj.get("type") == "job":
            await self.wait_job(obj["id"])
            return "job_completed", text
        reply = self.trace.last("reply")
        if reply.get("query"):
            return "query_completed", text
        kind = (answer.get("interaction") or {}).get("kind")
        return (
            "confirmation_requested"
            if kind == "confirm"
            else "clarification_requested" if kind else "answered"
        ), text

    async def wait_job(self, jid):
        self.trace.emit("submitted", job_id=jid)
        start = time.monotonic()
        while True:
            data = (await self.http.get("/api/jobs", params=self.ids)).raise_for_status().json()
            job = next(j for j in data["jobs"] if j["id"] == jid)
            if job["status"] in ("SUCCESS", "FAILED", "CANCELED"):
                break
            await asyncio.sleep(0.65)
        self.trace.emit("job", status=job["status"], seconds=time.monotonic() - start, job_id=jid)
        if job["status"] != "SUCCESS":
            raise ValueError(str(job.get("diagnosis") or job["status"])[:280])
        kind = {"signal_control": "report_pdf", "traffic_generation": "routes", "traffic_edit": "routes"}.get(
            self.trace.validator, "network"
        )
        path = await self.manager.artifact(
            self.ids["user_id"], job["network_id"], kind, session_id=self.ids["session_id"]
        )
        if not path or not path.parent.resolve().is_relative_to(self.trace.root / "raw" / "artifacts"):
            raise Review("产物不在本次隔离目录")
        self.trace.emit("artifact", directory=path.parent.resolve().relative_to(self.trace.root).as_posix())
        result = (
            await self.http.post("/api/chat/resume-job", json=dict(**self.ids, job_id=jid))
        ).raise_for_status()
        if not result.json()["resumed"]:
            raise Review("未收到作业终态回执")
        history = (await self.http.get("/api/chat/history", params=self.ids)).raise_for_status().json()
        final = history["messages"][-1]
        if (final.get("interaction") or {}).get("kind") == "system_error" or not final.get("text"):
            raise ValueError("作业完成通知生成失败")
        self.trace.emit("notification", text=final["text"])

    async def close_pending(self):
        if len(self.trace.of("submitted")) > len(self.trace.of("job")):
            jid = self.trace.last("submitted")["job_id"]
            from backend.simulation.resources import JobConflictError

            try:
                await self.manager.cancel_job(self.ids["user_id"], jid, session_id=self.ids["session_id"])
            except JobConflictError:
                logger.info("作业已结束，无需取消 {}", jid)
            else:
                logger.warning("已请求取消本次未结束作业 {}", jid)
