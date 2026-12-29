"""Local command line for the MyLight service hosted on the configured SSH server."""

import argparse
import asyncio

from backend.config.config import settings
from backend.infrastructure.logging import configure_logging, logger
from backend.infrastructure.sumo.signals import remote, service_manager
from backend.infrastructure.sumo.signals.tunnel import Tunnel


async def manage(action):
    if not settings.mylight_ssh_enabled or settings.mylight_remote_host.strip() != '127.0.0.1':
        raise ValueError('服务管理需要开启 MYLIGHT_SSH_ENABLED，远端地址使用 127.0.0.1。')
    link = Tunnel(ephemeral=True)
    try:
        await link.ensure(None if action in ('stop', 'logs') else remote.endpoint())

        async def probe():
            return await remote.catalog(probe=True, link=link)

        if action == 'logs':
            await service_manager.logs(link)
        elif action == 'status':
            await service_manager.status(link, probe)
        else:
            if action in ('stop', 'restart'):
                await service_manager.stop(link)
            if action in ('start', 'restart'):
                await service_manager.start(link, probe)
    finally:
        await link.close()


def main():
    parser = argparse.ArgumentParser(description='通过 SSH 管理 MyLight 信号控制服务')
    parser.add_argument('action', choices=['start', 'status', 'stop', 'restart', 'logs'])
    args = parser.parse_args()
    configure_logging(
        level=settings.log_level,
        log_dir=settings.log_dir,
        file_level=settings.log_file_level,
        rotation=settings.log_rotation,
        retention=settings.log_retention,
    )
    try:
        asyncio.run(manage(args.action))
    except TimeoutError:
        logger.error('[MyLight] 等待服务退出超时，请检查远端会话。')
        return 1
    except (RuntimeError, ValueError) as exc:
        logger.error('[MyLight] {} 失败，{}', args.action, exc)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
