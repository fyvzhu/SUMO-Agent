"""One password-authenticated, loopback-only MyLight forwarder per ASGI process."""
import asyncio
import errno
from pathlib import Path
import select
import socket
import socketserver
import threading
from time import perf_counter

import paramiko

from backend.config.config import settings
from backend.infrastructure.logging import logger

KNOWN_HOSTS = Path.home() / '.ssh' / 'known_hosts'


class TunnelError(RuntimeError):
    """Sanitized diagnostics. Never propagate a remote banner or authentication data."""


class TemporaryTunnelError(TunnelError):
    pass


def number(value, field, maximum=65535):
    if not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 5 or not 1 <= int(value) <= maximum:
        raise TunnelError(f'{field} 应为 1 至 {maximum} 的整数。')
    return int(value)


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        link = self.server.link
        transport = link.transport
        if transport is None or not transport.is_active():
            return
        try:
            channel = transport.open_channel('direct-tcpip',link.destination,self.client_address,timeout=link.timeout)
        except paramiko.ChannelException as exc:
            reason = {1:'SSH 服务器禁止端口转发', 2:'目标端口连接失败，请检查远程 MyLight 是否已启动'}.get(
                exc.code, 'SSH 服务器无法打开转发通道')
            logger.warning('[MyLight] {}，远程端口={} code={}',reason,link.destination[1],exc.code)
            return
        except (OSError, EOFError, paramiko.SSHException) as exc:
            logger.warning('[MyLight] SSH 转发通道不可用，类型={}', type(exc).__name__)
            return
        with channel:
            try:
                sock = self.request
                sock.settimeout(settings.http_timeout_seconds)
                channel.settimeout(settings.http_timeout_seconds)
                while transport.is_active():
                    # Even a closed channel can still have buffered response bytes.
                    readable, _, _ = select.select([sock,channel],[],[],1)
                    for source in readable:
                        chunk = source.recv(65536)
                        if not chunk:
                            return
                        (channel if source is sock else sock).sendall(chunk)
            except (OSError, EOFError, ValueError, paramiko.SSHException) as exc:
                logger.debug('[MyLight] 转发流已关闭，类型={}', type(exc).__name__)


class Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 32

    def server_bind(self):
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        else:
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        super().server_bind()

    def handle_error(self, request, client_address):
        logger.warning('[MyLight] 转发流异常结束，请检查 SSH 隧道及远程服务状态。')


class Tunnel:
    def __init__(self, *, ephemeral=False):
        self.ephemeral = ephemeral
        self.lock = asyncio.Lock()
        self.server = self.thread = self.ssh = None
        self.closed = False
        self.failure = None
        self.generation = 0

    @property
    def transport(self):
        ssh = self.ssh
        return ssh.get_transport() if ssh else None

    @property
    def connected(self):
        transport = self.transport
        return bool(transport and transport.is_authenticated() and transport.is_active())

    def bind(self, url):
        self.host = settings.mylight_ssh_host.strip()
        self.user = settings.mylight_ssh_user.strip()
        remote = settings.mylight_remote_host.strip()
        if not self.host or not self.user or not remote or not settings.mylight_ssh_password:
            raise TunnelError('请配置 MYLIGHT_SSH_HOST、MYLIGHT_SSH_USER、MYLIGHT_SSH_PASSWORD 和 MYLIGHT_REMOTE_HOST。')
        self.port = number(settings.mylight_ssh_port,'MYLIGHT_SSH_PORT')
        self.destination = (remote,number(settings.mylight_remote_port,'MYLIGHT_REMOTE_PORT'))
        self.timeout = number(settings.mylight_ssh_connect_timeout,'MYLIGHT_SSH_CONNECT_TIMEOUT')
        if url is None:  # SSH-only operations do not need a local listener.
            return
        if url.scheme != 'http' or url.host != '127.0.0.1' or not url.port or url.path != '/':
            raise TunnelError('自动转发要求 MYLIGHT_BASE_URL 为 http://127.0.0.1:本地端口，不带 /v1。')
        try:
            self.server = Listener((url.host, 0 if self.ephemeral else url.port), Forward)
        except OSError as exc:
            if exc.errno == errno.EACCES:
                reason = '绑定权限不足，请检查系统保留端口或已有独占监听'
            elif exc.errno == errno.EADDRINUSE:
                reason = '已被占用，请检查手动 SSH 隧道或更换本地端口'
            else:
                reason = f'监听失败，系统错误码 {exc.errno}'
            raise TemporaryTunnelError(f'本地端口 {url.port} {reason}。') from None
        self.server.link = self

    def login(self):
        ssh = paramiko.SSHClient()
        try:
            try:
                ssh.load_host_keys(str(KNOWN_HOSTS))
            except (OSError, ValueError, paramiko.SSHException):
                raise TunnelError('无法读取 SSH 主机密钥，请核验 ~/.ssh/known_hosts。') from None
            name = self.host if self.port == 22 else f'[{self.host}]:{self.port}'
            if name not in ssh.get_host_keys():
                raise TunnelError('未找到 SSH 主机密钥，请先用 OpenSSH 核验主机指纹并保存到 known_hosts。')
            ssh.connect(self.host,port=self.port,username=self.user,password=settings.mylight_ssh_password,
                        allow_agent=False,look_for_keys=False,timeout=self.timeout,auth_timeout=self.timeout,
                        banner_timeout=self.timeout,channel_timeout=self.timeout)
            transport = ssh.get_transport()
            transport.set_keepalive(30)
            if hasattr(socket,'SIO_KEEPALIVE_VALS'):
                # Windows TCP detects a silent network loss even when there is no active job.
                transport.sock.ioctl(socket.SIO_KEEPALIVE_VALS,(1,30000,5000))
            return ssh
        except BaseException:
            ssh.close()
            raise

    async def connect(self):
        pending = asyncio.create_task(asyncio.to_thread(self.login))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Cancellation cannot stop a worker thread. Dispose even a late successful login.
            def dispose(task):
                if not task.cancelled() and not task.exception():
                    task.result().close()
            pending.add_done_callback(dispose)
            raise
        except paramiko.BadHostKeyException:
            raise TunnelError('SSH 主机密钥不匹配，已拒绝连接。请先核实服务器指纹。') from None
        except paramiko.AuthenticationException:
            raise TunnelError('SSH 密码认证失败，请核对 SSH 用户名、密码和服务器认证策略。') from None
        except socket.gaierror:
            raise TunnelError('无法解析 SSH 主机名，请检查 MYLIGHT_SSH_HOST。') from None

    async def ensure(self, url):
        async with self.lock:
            if self.closed:
                raise TunnelError('SSH 隧道正在关闭。')
            if self.connected:
                return
            if self.failure:
                raise TunnelError(self.failure)
            if self.ssh:
                self.ssh.close()
                self.ssh = None
                logger.warning('[MyLight] SSH 连接中断，正在重连。')
            start = perf_counter()
            try:
                if not self.server:
                    self.bind(url)
                if self.server:
                    logger.info('[MyLight] 正在建立 SSH 隧道，本地端口={} 远程端口={}',
                                self.server.server_address[1],self.destination[1])
                for attempt in range(3):
                    try:
                        self.ssh = await self.connect()
                        break
                    except (OSError,EOFError,paramiko.SSHException) as exc:
                        if isinstance(exc,TimeoutError):
                            cause = 'SSH 连接超时'
                        elif isinstance(exc,paramiko.ssh_exception.NoValidConnectionsError):
                            cause = 'SSH 连接被拒绝，请检查实例状态和 SSH 端口'
                        else:
                            cause = f'SSH 网络或协议错误（{type(exc).__name__}）'
                        if attempt == 2:
                            raise TemporaryTunnelError(cause+'，已达到重试上限。') from None
                        logger.warning('[MyLight] {}，第 {} 次重试。',cause,attempt+1)
                        await asyncio.sleep(attempt+1)
            except TunnelError as exc:
                if not isinstance(exc,TemporaryTunnelError):
                    self.failure = str(exc)
                if self.server and not self.thread:
                    self.server.server_close()
                    self.server = None
                logger.error('[MyLight] {}',exc)
                raise
            if not self.server:
                logger.info('[MyLight] SSH 管理连接已建立')
                return
            if not self.thread:
                self.thread = threading.Thread(target=self.server.serve_forever,args=(.1,),
                                               name='mylight-forward',daemon=True)
                self.thread.start()
            self.generation += 1
            logger.success('[MyLight] SSH 隧道建立成功，本地端口={} 耗时={:.2f} 秒',
                           self.server.server_address[1],perf_counter()-start)

    async def execute(self, command):
        """Run a bounded management command on a separate channel of this connection."""
        transport = self.transport
        if not transport or not transport.is_active():
            raise TunnelError('SSH 管理连接已断开。')

        def run(channel):
            channel.set_combine_stderr(True)
            channel.settimeout(self.timeout)
            channel.exec_command(command)
            output = bytearray()
            while chunk := channel.recv(8192):
                output.extend(chunk)
                if len(output) > 65536:
                    raise TunnelError('远程管理命令输出过长。')
            return channel.recv_exit_status(), output.decode('utf-8', errors='replace').strip()

        try:
            channel = await asyncio.to_thread(transport.open_session, timeout=self.timeout)
            with channel:
                async with asyncio.timeout(self.timeout):
                    return await asyncio.to_thread(run, channel)
        except TimeoutError:
            raise TunnelError('SSH 管理命令超时，请检查远端状态。') from None
        except (EOFError, OSError, paramiko.SSHException) as exc:
            raise TunnelError(f'SSH 管理命令失败（{type(exc).__name__}）。') from None

    async def close(self):
        self.closed = True
        async with self.lock:
            if self.ssh:
                self.ssh.close()
            if self.server:
                if self.thread:
                    await asyncio.to_thread(self.server.shutdown)
                    self.thread.join()
                self.server.server_close()
                logger.info('[MyLight] 本进程的 SSH 隧道已关闭。')
