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


def _purpose(command, log_file):
    if '--version' in command:
        return '工具版本查询'
    if '--plain-output-prefix' in command:
        return '导出路网 PlainXML'
    if '--node-files' in command:
        return '路网重建'
    if '--osm-files' in command:
        return '背景转换' if 'polyconvert' in Path(command[0]).stem else '真实路网转换'
    if '--grid' in command:
        return '简化路网生成'
    if log_file and log_file.stem in ('duarouter', 'sumo-load', 'connection_repair', 'connected_core'):
        return {'duarouter': '路径探测', 'sumo-load': '路网加载', 'connection_repair': '连接修复',
                'connected_core': '连通核心提取'}[log_file.stem]
    binary = Path(command[0]).stem.lower()
    if binary.startswith('python') and len(command)>1:
        return '运行车流工具 ' + Path(command[1]).name
    if '--summary-output' in command:
        return '车流负载试跑'
    return {'netconvert':'路网转换', 'polyconvert':'背景转换', 'sumo':'仿真加载',
            'duarouter':'车流路由', 'od2trips':'OD 需求转换', 'jtrrouter':'转向路径分配',
            'dfrouter':'检测器流量分配'}.get(binary, '外部工具调用')


async def _run_native(command: list[str], log_file: Path | None = None) -> str:
    """不接受 shell 字符串或额外 CLI 拼接。调用方 timeout 会传播取消。"""
    log = log_file.open("xb") if log_file is not None else None
    process = None
    started = time.monotonic()
    purpose = _purpose(command, log_file)
    binary = Path(command[0]).name
    logger.debug('[外部工具] {}，启动 {}。', purpose, binary)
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
        logger.debug('[外部工具] {}，{} 退出码 0，耗时 {:.2f} 秒。', purpose, binary, time.monotonic()-started)
        return output
    except BaseException as exc:
        if isinstance(exc, Exception):
            exc.log_stage = purpose
        logger.debug('[外部工具] {}，{} 未完成，耗时 {:.2f} 秒，原因 {}。',
                     purpose, binary, time.monotonic()-started, str(exc) or type(exc).__name__)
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
