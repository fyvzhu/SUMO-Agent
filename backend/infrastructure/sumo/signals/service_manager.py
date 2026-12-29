"""Manage only the dedicated MyLight tmux session on the SSH server."""

import asyncio
import re
import shlex
from time import monotonic

from backend.config.config import settings
from backend.infrastructure.logging import logger, redact

SESSION = 'mylight_service'
MARKER = 'SUMO_AGENT_SERVICE=mylight'
STARTUP_TIMEOUT = 60


def _path(value, field):
    if not value.startswith('/') or any(ord(c) < 32 for c in value):
        raise ValueError(f'{field} 需要远端 Linux 绝对路径。')
    return value


async def _listening(link):
    # The local SSH listener accepts TCP even when its remote destination is down.
    host, port = link.destination
    if host != '127.0.0.1':
        raise ValueError('远程服务管理仅支持 SSH 主机本机的 127.0.0.1。')
    check = (
        'import errno,socket; s=socket.socket(); s.settimeout(2); '
        f'r=s.connect_ex(("127.0.0.1",{port})); '
        'exit(0 if not r else 10 if r==errno.ECONNREFUSED else 11)'
    )
    code, _ = await link.execute(shlex.join(['python3', '-c', check]))
    if code not in (0, 10):
        raise RuntimeError(f'无法确认远程端口 {port} 状态，请检查 SSH 主机的 python3 和网络。')
    return code == 0


async def _session(link):
    code, output = await link.execute(f'tmux has-session -t ={SESSION}')
    if code == 0:
        return True
    if code == 1 and any(
        msg in output for msg in ("can't find session", 'no server running', 'No such file')
    ):
        return False
    raise RuntimeError(f'无法检查 tmux 会话，请检查 tmux 命令和访问权限（退出码 {code}）。')


async def _launch(link):
    directory = _path(settings.mylight_remote_project_dir, 'MYLIGHT_REMOTE_PROJECT_DIR')
    env = settings.mylight_remote_sumo_env
    script = 'exec .venv/bin/python -B -m http_service.main'
    if env:
        _path(env, 'MYLIGHT_REMOTE_SUMO_ENV')
        script = 'source "$1" && ' + script
    # tmux executes multiple arguments directly. Neither path becomes Bash source.
    command = shlex.join(
        [
            'tmux',
            'new-session',
            '-d',
            '-s',
            SESSION,
            '-e',
            MARKER,
            'bash',
            '-c',
            'cd -- "$2" && ' + script,
            'mylight',
            env,
            directory,
        ]
    )
    code, output = await link.execute(command)
    if code and not ('duplicate session' in output and await _session(link)):
        raise RuntimeError(f'创建 tmux 会话失败（退出码 {code}），请检查 tmux 和项目路径。')
    logger.info('[MyLight] 已提交启动请求，会话={}，等待 HTTP 服务就绪', SESSION)


async def _startup_error(link):
    # A detached shell can exit before MyLight opens service.log. Diagnose only on failure.
    root = shlex.quote(settings.mylight_remote_project_dir)
    env = shlex.quote(settings.mylight_remote_sumo_env)
    code, _ = await link.execute(
        f'cd -- {root} || exit 20; '
        f'if [ -n {env} ] && [ ! -r {env} ]; then exit 21; fi; '
        'test -x .venv/bin/python || exit 22'
    )
    return {
        20: '无法进入远端项目目录，请检查 MYLIGHT_REMOTE_PROJECT_DIR。',
        21: 'SUMO 环境脚本不可读，请检查 MYLIGHT_REMOTE_SUMO_ENV。',
        22: '远端 .venv/bin/python 不存在或不可执行。',
    }.get(code, '请检查 SUMO 环境脚本的执行结果和 MyLight 服务日志。')


async def start(link, probe):
    """Run once per backend startup or explicit start. Never restart an answering service."""
    started = monotonic()
    if await _listening(link):
        await probe()
        logger.success('[MyLight] 复用已有服务，检查耗时 {:.2f} 秒', monotonic() - started)
        return
    if not await _session(link):
        await _launch(link)
    else:
        logger.info('[MyLight] 已存在 {} 会话，等待服务就绪', SESSION)
    try:
        async with asyncio.timeout(STARTUP_TIMEOUT):
            while not await _listening(link):
                if not await _session(link):
                    raise RuntimeError('MyLight 会话提前退出，' + await _startup_error(link))
                await asyncio.sleep(1)
            await probe()
    except TimeoutError:
        raise RuntimeError(f'MyLight 启动等待超过 {STARTUP_TIMEOUT} 秒，请查看 status 和 logs。') from None
    logger.success('[MyLight] 远程服务已就绪，启动检查耗时 {:.2f} 秒', monotonic() - started)


async def status(link, probe):
    exists = await _session(link)
    logger.info(
        '[MyLight] tmux 会话 {} {}，远端端口={}', SESSION, '存在' if exists else '不存在', link.destination[1]
    )
    if not await _listening(link):
        raise RuntimeError('远程服务尚未监听，可能正在启动。' if exists else '远程服务未运行。')
    await probe()
    logger.success('[MyLight] 信号控制服务连接成功，算法目录校验通过')


async def stop(link):
    if not await _session(link):
        if await _listening(link):
            raise RuntimeError('端口已有外部服务，不接管或停止。')
        logger.info('[MyLight] 远程服务已停止')
        return
    code, marker = await link.execute(f'tmux show-environment -t ={SESSION} SUMO_AGENT_SERVICE')
    if code or marker != MARKER:
        raise RuntimeError('该会话并非 SUMO Agent 创建，拒绝停止。')
    code, pane = await link.execute(f"tmux list-panes -s -t ={SESSION} -F '#{{pane_id}}'")
    if code or not re.fullmatch(r'%\d+', pane):
        raise RuntimeError('无法确定唯一服务窗格，拒绝停止。')
    logger.warning('[MyLight] 正在停止 {}，会中断尚未完成的评测', SESSION)
    code, _ = await link.execute(f'tmux send-keys -t {pane} C-c')
    if code:
        raise RuntimeError('发送停止请求失败。')
    async with asyncio.timeout(30):
        while await _session(link):
            await asyncio.sleep(0.5)
    if await _listening(link):
        raise RuntimeError('会话已退出，但端口仍被占用，停止后续操作。')
    logger.success('[MyLight] 远程服务已停止')


async def logs(link):
    root = _path(settings.mylight_remote_project_dir, 'MYLIGHT_REMOTE_PROJECT_DIR')
    code, text = await link.execute(
        shlex.join(['tail', '-n', '100', '--', root + '/http_service/log/service.log'])
    )
    if code:
        raise RuntimeError('无法读取 http_service/log/service.log，请检查目录或服务是否启动过。')
    # Remote output is for this invocation only, not a second permanent log.
    print(redact(re.sub(r'[\x00-\x09\x0b-\x1f\x7f]', '', text)))
