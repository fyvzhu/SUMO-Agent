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
                 real_network_timeout_seconds: float = 900,
                 traffic_cache_root: Path | None = None, traffic_probe_seconds: float = 900,
                 traffic_probe_limit: int = 7, traffic_calibration_timeout_seconds: float = 90,
                 traffic_measure_timeout_seconds: float = 90, traffic_max_vehicles: int = 100000):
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
        if min(background_timeout_seconds,real_network_timeout_seconds)<=0:
            raise ValueError('Invalid background execution budget')
        self.background_timeout_seconds=background_timeout_seconds
        self.real_network_timeout_seconds=real_network_timeout_seconds
        if (min(traffic_probe_seconds, traffic_calibration_timeout_seconds, traffic_measure_timeout_seconds) <= 0
                or not 2 <= traffic_probe_limit <= 12 or traffic_max_vehicles < 1):
            raise ValueError('Invalid traffic calibration budget')
        self.traffic_cache_root = (Path(traffic_cache_root) if traffic_cache_root is not None
                                   else self.skill_root.parent.parent/'workspace/cache/traffic')
        self.traffic_probe_seconds = traffic_probe_seconds
        self.traffic_probe_limit = traffic_probe_limit
        self.traffic_calibration_timeout_seconds = traffic_calibration_timeout_seconds
        self.traffic_measure_timeout_seconds = traffic_measure_timeout_seconds
        self.traffic_max_vehicles = traffic_max_vehicles

    async def invoke(self, skill_name: str, parameters: dict, output_dir: Path | None = None,
                     cancel_event: asyncio.Event | None = None,
                     progress: Callable[[str], Awaitable[None]] | None = None,
                     manifest_name: str = "manifest.json", allow_existing_output: bool = False,
                     experiment_cache: Path | None = None) -> SkillResult:
        from .registry import GuideSpec
        spec = self.registry.get(skill_name)
        if isinstance(spec, GuideSpec):
            raise ValueError("指导与编排技能只能由规划器读取")
        logger.debug('[技能调用] 开始加载并校验 {}', skill_name)
        manifest = load_manifest(self.skill_root, skill_name, self.registry)
        parsed = spec.parameter_model.model_validate(parameters)
        task_label={'traffic-query-skill':'车流查询','traffic-edit-skill':'车流修改'}.get(
            skill_name,'车流生成' if skill_name.startswith('traffic-') else '技能执行')
        if hasattr(parsed, 'validate_complete'):
            parsed.validate_complete()
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError(task_label+'已取消')
        if not spec.read_only and output_dir is None:
            raise ValueError('生成或修改 Skill 必须提供受控输出目录')
        output_options = ({"manifest_name": manifest_name, "allow_existing_output": allow_existing_output}
                          if allow_existing_output or manifest_name != "manifest.json" else {})
        if skill_name == 'signal-control-skill':
            output_options['cache'] = experiment_cache
        operation = asyncio.create_task(spec.execute(
            parsed, Path(output_dir) if output_dir is not None else None,
            self, manifest.version, progress, **output_options))
        cancellation = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            execution_timeout=(self.real_network_timeout_seconds if skill_name=='real-network-generation-skill' else self.timeout_seconds)
            if skill_name == 'signal-control-skill':
                execution_timeout *= len(parsed.strategies)*len(parsed.seeds)
            async with asyncio.timeout(execution_timeout):
                if cancellation is not None:
                    done, _ = await asyncio.wait({operation, cancellation}, return_when=asyncio.FIRST_COMPLETED)
                    if cancellation in done:
                        raise asyncio.CancelledError(task_label+'已取消')
                result=await operation
            if skill_name=='real-network-generation-skill':
                from backend.infrastructure.sumo.background import prepare_result_background
                from backend.infrastructure.artifacts import write_manifest
                # CLI callers also prepare a default background, under a separate deadline.
                async def prepare_layers():
                    from backend.infrastructure.sumo.admin_zones import prepare_zones
                    background = await prepare_result_background(result, self)
                    return await prepare_zones(background, self)

                preparation = asyncio.create_task(prepare_layers())
                try:
                    if cancellation is not None:
                        done,_=await asyncio.wait({preparation,cancellation},return_when=asyncio.FIRST_COMPLETED)
                        if cancellation in done:raise asyncio.CancelledError(task_label+'已取消')
                    result=await preparation
                    write_manifest(Path(output_dir),result.metadata,Path(result.artifacts['metadata']).name)
                finally:
                    preparation.cancel()
                    with contextlib.suppress(asyncio.CancelledError,Exception):await preparation
            logger.debug('[技能返回] {} 已返回结果，等待调用方核验。', skill_name)
            return result
        except asyncio.CancelledError:
            logger.debug('[技能取消] 已取消 {}，正在释放执行资源。', skill_name)
            raise
        except TimeoutError as exc:
            logger.warning('[技能超时] {} 超过 {} 秒时限，正在终止处理。', skill_name, execution_timeout)
            raise RuntimeError(f"{task_label}超过总时限 {execution_timeout} 秒，已终止执行") from exc
        except Exception as exc:
            logger.debug('[技能失败] {} 执行中止，异常类型 {}', skill_name, type(exc).__name__)
            raise
        finally:
            operation.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await operation
            if cancellation is not None:
                cancellation.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cancellation
