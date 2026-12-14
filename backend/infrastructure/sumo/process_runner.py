"""参数列表执行；取消或超时时回收直接启动的 netconvert 进程。"""
from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
import time
from pathlib import Path
from backend.infrastructure.logging import logger


async def _terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=3)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


async def _run_native(command: list[str], log_file: Path | None = None) -> str:
    """不接受 shell 字符串或额外 CLI 拼接。调用方 timeout 会传播取消。"""
    log = log_file.open("xb") if log_file is not None else None
    process = None
    started = time.monotonic()
    logger.info('SUMO process started binary={}', Path(command[0]).name)
    try:
        # shield 启动阶段，避免取消恰好发生在子进程创建后、句柄返回前。
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            *command, stdout=log if log else asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        ))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            process = await spawn
            raise
        if log:
            await process.wait()
            log.flush()
            with log_file.open("rb") as stream:
                stream.seek(max(0, log_file.stat().st_size - 16384))
                output = stream.read().decode("utf-8", errors="replace")
        else:
            stdout, _ = await process.communicate()
            output = stdout.decode("utf-8", errors="replace")
        if process.returncode:
            raise RuntimeError(f"{Path(command[0]).name} 退出码 {process.returncode}：{output[-4000:]}")
        logger.info('SUMO process completed binary={} elapsed={:.2f}s', Path(command[0]).name,
                    time.monotonic() - started)
        return output
    except BaseException:
        if process is not None:
            await asyncio.shield(_terminate(process))
        raise
    finally:
        if log:
            log.close()


def _run_on_proactor(command: list[str], log_file: Path | None, canceled: threading.Event) -> str:
    """Own the subprocess loop in its thread; cancellation still reaps the child."""
    async def operation():
        process = asyncio.create_task(_run_native(command, log_file))
        async def cancel_when_requested():
            while not canceled.is_set():
                await asyncio.sleep(0.02)
            process.cancel()
        watcher = asyncio.create_task(cancel_when_requested())
        try:
            return await process
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
    with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
        return runner.run(operation())


async def run_process(command: list[str], log_file: Path | None = None) -> str:
    """Run natively, bridging Windows reload's Selector loop to a Proactor thread."""
    if sys.platform != 'win32' or not isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
        return await _run_native(command, log_file)
    canceled = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(_run_on_proactor, command, log_file, canceled))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        canceled.set()
        # A caller's cancellation must not abandon the background execution thread.
        # Repeated cancellation also waits until the native runner has reaped its child.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                pass
            except Exception:
                break
        with contextlib.suppress(asyncio.CancelledError, Exception):
            worker.result()
        raise
