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
                 netgenerate_binary: str = "netgenerate", background_timeout_seconds: float = 120,
                 background_http_timeout_seconds: float = 20, background_attempts: int = 2,
                 background_cache_ttl_seconds: float = 86400, background_cache_root: Path | None = None):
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
        if min(background_timeout_seconds,background_http_timeout_seconds,background_cache_ttl_seconds)<=0 or not 1<=background_attempts<=5:
            raise ValueError('Invalid background execution budget')
        self.background_timeout_seconds=background_timeout_seconds
        self.background_http_timeout_seconds=background_http_timeout_seconds
        self.background_attempts=background_attempts
        self.background_cache_ttl_seconds=background_cache_ttl_seconds
        self.background_cache_root=background_cache_root

    async def invoke(self, skill_name: str, parameters: dict, output_dir: Path | None = None,
                     cancel_event: asyncio.Event | None = None,
                     progress: Callable[[str], Awaitable[None]] | None = None,
                     manifest_name: str = "manifest.json", allow_existing_output: bool = False,
                     source_network: Path | None = None, source_sha256: str | None = None,
                     source_osm: Path | None = None, defer_background: bool = False) -> SkillResult:
        spec = self.registry.get(skill_name)
        logger.info('Skill started name={}', skill_name)
        manifest = load_manifest(self.skill_root, skill_name, self.registry)
        parsed = spec.parameter_model.model_validate(parameters)
        task_label='车流生成' if skill_name.startswith('traffic-') else '技能执行'
        if hasattr(parsed, 'validate_complete'):
            parsed.validate_complete()
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError(task_label+'已取消')
        if not spec.read_only and output_dir is None:
            raise ValueError('生成或修改 Skill 必须提供受控输出目录')
        output_options = ({"manifest_name": manifest_name, "allow_existing_output": allow_existing_output}
                          if allow_existing_output or manifest_name != "manifest.json" else {})
        if source_network is not None:
            if skill_name!='real-network-generation-skill':raise ValueError('只有真实路网 Skill 支持补充背景')
            output_options.update(source_network=source_network,source_sha256=source_sha256,source_osm=source_osm)
        operation = asyncio.create_task(spec.execute(
            parsed, Path(output_dir) if output_dir is not None else None,
            self, manifest.version, progress, **output_options))
        cancellation = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                if cancellation is not None:
                    done, _ = await asyncio.wait({operation, cancellation}, return_when=asyncio.FIRST_COMPLETED)
                    if cancellation in done:
                        raise asyncio.CancelledError(task_label+'已取消')
                result=await operation
            if skill_name=='real-network-generation-skill' and not defer_background:
                from backend.infrastructure.sumo.background import prepare_result_background
                from backend.infrastructure.artifacts import write_manifest
                # CLI callers also prepare a default background, under a separate deadline.
                preparation=asyncio.create_task(prepare_result_background(result,self))
                try:
                    if cancellation is not None:
                        done,_=await asyncio.wait({preparation,cancellation},return_when=asyncio.FIRST_COMPLETED)
                        if cancellation in done:raise asyncio.CancelledError(task_label+'已取消')
                    result=await preparation
                    write_manifest(Path(output_dir),result.metadata,Path(result.artifacts['metadata']).name)
                finally:
                    preparation.cancel()
                    with contextlib.suppress(asyncio.CancelledError,Exception):await preparation
            return result
        except TimeoutError as exc:
            logger.warning('Skill deadline exceeded name={} seconds={}', skill_name, self.timeout_seconds)
            raise RuntimeError(f"{task_label}超过总时限 {self.timeout_seconds} 秒，已终止执行") from exc
        finally:
            operation.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await operation
            if cancellation is not None:
                cancellation.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cancellation
            logger.info('Skill execution ended name={}', skill_name)
