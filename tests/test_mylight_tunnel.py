"""Exercise actual password authentication and SSH channels on loopback only."""
import asyncio
import secrets
import select
import socket
import socketserver
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import paramiko

from backend.config.config import settings
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.signals import remote
from mylight_service import service


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Login(paramiko.ServerInterface):
    def __init__(self, server):
        self.server = server

    def check_auth_password(self, username, password):
        self.server.attempts += 1
        if username == 'tester' and secrets.compare_digest(password,self.server.password):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return 'password'

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        if destination != self.server.dest:
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        return paramiko.OPEN_SUCCEEDED


def pipe(channel, dest):
    with channel, socket.create_connection(dest, timeout=4) as sock:
        try:
            while not channel.closed:
                for stream in select.select([sock,channel],[],[],.1)[0]:
                    data = stream.recv(65536)
                    if not data:
                        return
                    (channel if stream is sock else sock).sendall(data)
        except (OSError, EOFError):
            pass


class SSHHandler(socketserver.BaseRequestHandler):
    def handle(self):
        t = paramiko.Transport(self.request)
        self.server.transports.append(t)
        try:
            t.add_server_key(self.server.key)
            t.start_server(server=Login(self.server))
            while t.is_active():
                channel = t.accept(.1)
                if channel:
                    threading.Thread(target=pipe,args=(channel,self.server.dest),daemon=True).start()
        except (EOFError, OSError, paramiko.SSHException):
            pass
        finally:
            t.close()


@contextmanager
def loopback():
    from backend.infrastructure.sumo.signals import tunnel
    with service() as http, tempfile.TemporaryDirectory() as folder, \
            socketserver.ThreadingTCPServer(('127.0.0.1',0),SSHHandler) as ssh:
        ssh.daemon_threads = True
        ssh.dest = http.server_address
        ssh.password = secrets.token_hex(12)
        ssh.key = paramiko.RSAKey.generate(2048)
        ssh.attempts = 0
        ssh.transports = []
        ssh.port = free_port()
        known = Path(folder)/'known_hosts'
        known.write_text(f'[127.0.0.1]:{ssh.server_address[1]} ssh-rsa {ssh.key.get_base64()}\n',encoding='utf8')
        thread = threading.Thread(target=ssh.serve_forever,args=(.05,),daemon=True)
        thread.start()
        try:
            with patch.object(tunnel,'KNOWN_HOSTS',known), patch.dict(vars(settings),
                    mylight_base_url=f'http://127.0.0.1:{ssh.port}', mylight_ssh_enabled=True,
                    mylight_ssh_host='127.0.0.1', mylight_ssh_port=ssh.server_address[1],
                    mylight_ssh_user='tester', mylight_ssh_password=ssh.password,
                    mylight_remote_host='127.0.0.1', mylight_remote_port=ssh.dest[1],
                    mylight_ssh_connect_timeout=2):
                yield ssh
        finally:
            for transport in ssh.transports:
                transport.close()
            ssh.shutdown()
            thread.join(2)


async def until(condition, timeout=8):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.05)


class TunnelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logs=[]
        sink=logger.add(lambda msg:self.logs.append(str(msg)))
        self.addCleanup(logger.remove,sink)

    async def test_automatic_start_reconnect_concurrency_and_reload(self):
        with loopback() as ssh:
            for _ in range(2):
                self.logs.clear()
                async with remote.connection_lifespan():
                    await until(lambda:any('信号控制服务连接成功' in s for s in self.logs))
                    count=ssh.attempts
                    results=await asyncio.gather(*(remote.catalog() for _ in range(3)))
                    self.assertTrue(all('fixed_time' in result for result in results))
                    self.assertEqual(ssh.attempts,count)
                    self.logs.clear()
                    ssh.transports[-1].close()
                    await until(lambda:any('信号控制服务连接成功' in s for s in self.logs))
                    self.assertEqual(ssh.attempts,count+1)
                    self.assertNotIn(ssh.password,''.join(self.logs))
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',ssh.port))

    async def test_untrusted_and_changed_host_rejected_before_password(self):
        from backend.infrastructure.sumo.signals import tunnel
        with loopback() as ssh:
            key=paramiko.RSAKey.generate(2048)
            for content in ('',f'[127.0.0.1]:{ssh.server_address[1]} ssh-rsa {key.get_base64()}\n'):
                tunnel.KNOWN_HOSTS.write_text(content,encoding='utf8')
                with self.assertRaisesRegex(RuntimeError,'主机密钥'):
                    await remote.catalog()
            self.assertEqual(ssh.attempts,0)

    async def test_bad_password_not_retried_or_exposed(self):
        with loopback() as ssh:
            bad=secrets.token_hex(12)
            with patch.dict(vars(settings),mylight_ssh_password=bad):
                async with remote.connection_lifespan():
                    await until(lambda:any('SSH 密码认证失败' in line for line in self.logs))
                    with self.assertRaisesRegex(RuntimeError,'SSH 密码认证失败'):
                        await remote.catalog()
                    self.assertEqual(ssh.attempts,1)
                self.assertNotIn(bad,''.join(self.logs))

    async def test_occupied_port_never_reused_or_closed(self):
        with loopback() as ssh, socket.socket() as other:
            other.bind(('127.0.0.1',ssh.port))
            other.listen()
            with self.assertRaisesRegex(RuntimeError,'占用|权限'):
                await remote.catalog()
            self.assertEqual(ssh.attempts,0)
            self.assertTrue(other.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN))

    async def test_recover_on_demand_after_port_freed(self):
        with loopback() as ssh, socket.socket() as other:
            other.bind(('127.0.0.1',ssh.port))
            other.listen()
            async with remote.connection_lifespan():
                await until(lambda:any('服务检查未通过' in s for s in self.logs))
                self.assertEqual(ssh.attempts,0)
                other.close()
                self.assertIn('fixed_time',await remote.catalog())
                self.assertEqual(ssh.attempts,1)

    async def test_forwarded_http_authentication_failure(self):
        from mylight_service import Handler
        with loopback() as ssh, patch.object(Handler,'do_GET',lambda h:h.respond({},401)):
            with self.assertRaisesRegex(RuntimeError,'401.*MYLIGHT_API_KEY'):
                await remote.catalog()
            self.assertEqual(ssh.attempts,1)

    async def test_ssh_disabled_catalog_and_no_configuration(self):
        with service(),patch.dict(vars(settings),mylight_ssh_enabled=False):
            async with remote.connection_lifespan():
                await until(lambda:any('信号控制服务连接成功' in s for s in self.logs))
        with patch.dict(vars(settings),mylight_ssh_enabled=False,mylight_base_url=''):
            async with remote.connection_lifespan():
                with self.assertRaisesRegex(ValueError,'MYLIGHT_BASE_URL'):
                    await remote.catalog()

    async def test_job_uses_same_handle_after_drop_during_poll_and_download(self):
        from types import SimpleNamespace
        from zipfile import ZipFile
        from unittest.mock import AsyncMock
        from mylight_service import Handler

        params=SimpleNamespace(begin=0,end=90,seeds=list(range(1000,2000,100)),strategies=['fixed_time','custom_rl'])
        visited=[]
        get,post=Handler.do_GET,Handler.do_POST

        def submission(handler):
            visited.append(handler.path)
            post(handler)

        def interrupted(handler):
            path=handler.path
            visited.append(path)
            if path in ('/v1/evaluations/eval_1','/v1/evaluations/eval_1/results') and visited.count(path)==1:
                if path.endswith('results'):
                    handler.send_response(200)
                    handler.send_header('Content-Length','99999')
                    handler.end_headers()
                    handler.wfile.write(b'partial')
                    import time
                    time.sleep(.1)
                ssh.transports[-1].close()
                return
            get(handler)

        with loopback() as ssh, patch.object(Handler,'do_GET',interrupted), \
                patch.object(Handler,'do_POST',submission), tempfile.TemporaryDirectory() as folder:
            result=Path(folder)/'results.zip'
            net=Path(folder)/'network.net.xml'
            net.write_text('<net/>')
            routes=Path(folder)/'traffic.rou.xml'
            routes.write_text('<routes/>'+' '*200000)
            async with remote.connection_lifespan():
                await until(lambda:any('信号控制服务连接成功' in s for s in self.logs))
                job,_=await remote.evaluate(params,dict(network=net,routes=routes),result,
                    dict.fromkeys(params.strategies,0), AsyncMock())
            self.assertEqual(job,'eval_1')
            self.assertEqual(visited.count('/v1/evaluations'),1)
            self.assertEqual(visited.count('/v1/evaluations/eval_1/results'),2)
            with ZipFile(result) as z:
                self.assertEqual(z.read('scenario/traffic.rou.xml'),routes.read_bytes())
            self.assertTrue(result.read_bytes().startswith(b'PK'))

    async def test_network_failure_has_bounded_retries(self):
        from backend.infrastructure.sumo.signals.tunnel import Tunnel
        with loopback(),patch.object(Tunnel,'login',side_effect=TimeoutError()) as login:
            with self.assertRaisesRegex(RuntimeError,'超时.*重试上限'):
                await remote.catalog()
            self.assertEqual(login.call_count,3)

    async def test_invalid_ssh_config_never_contacts_http(self):
        with loopback() as ssh:
            for changes,expected in [({'mylight_ssh_port':0},'MYLIGHT_SSH_PORT'),
                                     ({'mylight_ssh_password':''},'MYLIGHT_SSH_PASSWORD'),
                                     ({'mylight_base_url':'https://example.org'},'127.0.0.1')]:
                with patch.dict(vars(settings),**changes),self.assertRaisesRegex(RuntimeError,expected):
                    await remote.catalog()
            self.assertEqual(ssh.attempts,0)
