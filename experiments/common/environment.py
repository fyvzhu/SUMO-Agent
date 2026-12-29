"""Private ASGI lifespan and throwaway MySQL, exclusively owned by this CLI."""

import asyncio
from contextlib import asynccontextmanager
import os
import secrets
import subprocess

import httpx
from loguru import logger


def docker(*args, **kwargs):
    return subprocess.check_output(["docker", *args], text=True, timeout=60, **kwargs).strip()


@asynccontextmanager
async def environment(root, remote):
    # Never connect to the user's MySQL for an experiment. No existing volumes mounted.
    password = secrets.token_hex(20)
    name = "sumo_agent_test_" + secrets.token_hex(6)
    logger.info("正在启动临时 MySQL {}", name)
    cid = docker(
        "run",
        "--rm",
        "-d",
        "--name",
        name,
        "--pull=never",
        "-e",
        "MYSQL_ROOT_PASSWORD",
        "-e",
        "MYSQL_DATABASE=" + name,
        "-p",
        "127.0.0.1::3306",
        "mysql:8.4",
        env={**os.environ, "MYSQL_ROOT_PASSWORD": password},
    )
    try:
        port = int(docker("port", cid, "3306/tcp").rsplit(":", 1)[1])
        for _ in range(90):
            if (
                subprocess.run(
                    ["docker", "exec", cid, "mysqladmin", "ping", "-h", "127.0.0.1"],
                    capture_output=True,
                    timeout=10,
                ).returncode
                == 0
            ):
                break
            await asyncio.sleep(1)
        else:
            raise TimeoutError("实验数据库未就绪")
        workspace = root / "workspace"
        options = dict(
            DATABASE_URL=f"mysql+aiomysql://root:{password}@127.0.0.1:{port}/{name}",
            WORKSPACE_ROOT=str(workspace),
            UPLOAD_ROOT=str(workspace / "uploads"),
            LOCAL_INPUT_ROOTS="",
            OUTPUT_ROOT=str(root / "raw" / "artifacts"),
            TRAFFIC_CACHE_ROOT=str(workspace / "traffic"),
            LOG_DIR=str(root / "logs" / "backend"),
            MYLIGHT_SSH_ENABLED="false",
            MYLIGHT_AUTO_START="false",
        )
        if not remote:
            options["MYLIGHT_BASE_URL"] = ""
        # Settings are constructed at import. Run only in a fresh CLI process.
        import sys

        if "backend.config.config" in sys.modules:
            raise RuntimeError("实验必须从独立进程启动，避免复用正式服务配置")
        os.environ.update(options)
        from backend.config.config import settings
        from backend.api.app import app
        from backend.api.dependencies import get_engine
        from .observation import InstrumentedAgent

        if (
            settings.database_url != options["DATABASE_URL"]
            or settings.output_root != root / "raw" / "artifacts"
        ):
            raise RuntimeError("隔离配置未生效")
        if not settings.llm_model or not settings.llm_api_key:
            raise ValueError("请在根目录 .env 设置模型与 API 密钥")
        if remote and not settings.mylight_base_url:
            raise ValueError("信控实验需已可访问的 MYLIGHT_BASE_URL")
        async with app.router.lifespan_context(app):
            engine = await get_engine()
            engine.agent = InstrumentedAgent()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://experiment.local", trust_env=False
            ) as client:
                yield client, app.state.job_manager, settings
    finally:
        docker("rm", "-f", cid)
        logger.info("临时数据库已回收 {}", name)
