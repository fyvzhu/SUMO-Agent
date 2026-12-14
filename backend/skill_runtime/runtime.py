"""SkillRuntime 是 API、作业执行器和 CLI 共用的唯一入口。"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from pathlib import Path

from .loader import load_manifest
from .models import SkillResult
from .registry import default_registry
from backend.infrastructure.logging import logger


class SkillRuntime:
    def __init__(self, skill_root: Path, timeout_seconds: int = 180,
                 http_timeout_seconds: int = 45, netconvert_binary: str = "netconvert",
                 sumo_home: str = "", user_agent: str = "SUMO-Agent/0.1 local research", registry=None,
                 netgenerate_binary: str = "netgenerate"):
        if timeout_seconds <= 0 or http_timeout_seconds <= 0:
            raise ValueError("执行超时和 HTTP 超时必须为正数")
        if not user_agent.strip() or "\r" in user_agent or "\n" in user_agent:
            raise ValueError("user_agent 必须为非空的单行字符串")
        self.skill_root = Path(skill_root)
        self.registry = registry if registry is not None else default_registry()
        self.timeout_seconds = timeout_seconds
        self.http_timeout_seconds = http_timeout_seconds
        self.netconvert_binary = netconvert_binary
        self.netgenerate_binary = netgenerate_binary
        self.sumo_home = sumo_home
        self.user_agent = user_agent

    async def invoke(self, skill_name: str, parameters: dict, output_dir: Path | None = None,
                     cancel_event: asyncio.Event | None = None,
                     progress: Callable[[str], Awaitable[None]] | None = None,
                     manifest_name: str = "manifest.json", allow_existing_output: bool = False) -> SkillResult:
        spec = self.registry.get(skill_name)
        logger.info('Skill started name={}', skill_name)
        manifest = load_manifest(self.skill_root, skill_name, self.registry)
        parsed = spec.parameter_model.model_validate(parameters)
        if hasattr(parsed, 'validate_complete'):
            parsed.validate_complete()
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("真实路网生成已取消")
        if not spec.read_only and output_dir is None:
            raise ValueError('生成或修改 Skill 必须提供受控输出目录')
        output_options = ({"manifest_name": manifest_name, "allow_existing_output": allow_existing_output}
                          if allow_existing_output or manifest_name != "manifest.json" else {})
        operation = asyncio.create_task(spec.execute(
            parsed, Path(output_dir) if output_dir is not None else None,
            self, manifest.version, progress, **output_options))
        cancellation = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                if cancellation is None:
                    return await operation
                done, _ = await asyncio.wait({operation, cancellation}, return_when=asyncio.FIRST_COMPLETED)
                if cancellation in done:
                    raise asyncio.CancelledError("真实路网生成已取消")
                return await operation
        except TimeoutError as exc:
            logger.warning('Skill deadline exceeded name={} seconds={}', skill_name, self.timeout_seconds)
            raise RuntimeError(f"真实路网生成超过总时限 {self.timeout_seconds} 秒，已终止执行") from exc
        finally:
            operation.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await operation
            if cancellation is not None:
                cancellation.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cancellation
            logger.info('Skill execution ended name={}', skill_name)
