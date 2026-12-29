"""MyLight v1. Only this client sees the endpoint, credentials and remote job handle."""
import asyncio
from contextlib import ExitStack, asynccontextmanager
import json
import re
from time import perf_counter
from uuid import uuid4

import httpx
from pydantic import TypeAdapter, ValidationError

from backend.config.config import settings
from backend.infrastructure.logging import logger
from .controllers import Algorithm
from . import service_manager
from .tunnel import Tunnel, TunnelError

MAX_BYTES = 1024**3
FAILURES = {
    'scene_incompatible': 'MyLight 无法为当前路网构建可用的相位或模型输入，请核对路网。',
    'algorithm_unavailable': '所选算法已不可用，请重新选择。',
    'invalid_demand': 'MyLight 无法加载本次车流，请核对路网及配套文件。',
}


_tunnel: Tunnel | None = None
_startup: asyncio.Task | None = None


def endpoint():
    try:
        url = httpx.URL(settings.mylight_base_url.strip())
    except httpx.InvalidURL:
        raise ValueError('MyLight 服务地址无效。') from None
    if not url.host:
        raise ValueError('尚未配置 MyLight 服务，请设置 MYLIGHT_BASE_URL 后重试。')
    if url.userinfo or url.query or url.fragment or not (
        url.scheme == 'https' or url.scheme == 'http' and url.host in {'localhost','127.0.0.1','::1'}
    ):
        raise ValueError('MyLight 需要 HTTPS 地址或本机 SSH 隧道地址。')
    return url


@asynccontextmanager
async def client(link=None):
    url = endpoint()
    headers = {}
    if settings.mylight_api_key:
        headers['Authorization'] = 'Bearer ' + settings.mylight_api_key
    # The ASGI worker owns the shared tunnel. A standalone script owns only its own client.
    link = link or _tunnel
    temporary = settings.mylight_ssh_enabled and link is None
    if temporary:
        link = Tunnel()

    async def check_connection(request):
        if link:
            await link.ensure(url)

    try:
        if link and link.ephemeral:
            await link.ensure(url)
            url = url.copy_with(port=link.server.server_address[1])
        async with httpx.AsyncClient(base_url=url, headers=headers, trust_env=False,
                                     event_hooks={'request':[check_connection]},
                                     timeout=httpx.Timeout(settings.http_timeout_seconds, connect=6)) as http:
            yield http
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        reason = {401:'身份验证失败，请检查 MYLIGHT_API_KEY',403:'服务拒绝访问，请核对权限',
                  404:'接口不存在，请核对服务地址和接口版本',500:'服务端内部错误，请检查远程日志',
                  502:'网关无法连接上游服务',503:'服务暂不可用',504:'网关等待超时'}.get(status,'请检查远程日志')
        logger.warning('[MyLight] 请求失败 HTTP {}，{}',status,reason)
        raise RuntimeError(f'MyLight 请求失败（HTTP {status}），{reason}。') from None
    except httpx.HTTPError as exc:
        if isinstance(exc,httpx.TimeoutException):
            reason = 'HTTP 请求超时，请检查网络和远程服务负载'
        elif link and link.connected:
            reason = 'SSH 已连接，但 HTTP 请求失败，请核对远程 MyLight 服务和监听端口'
        else:
            reason = '连接失败，请核对 MyLight 服务地址、远程服务和 SSH 隧道'
        logger.warning('[MyLight] {}，类型={}',reason,type(exc).__name__)
        raise RuntimeError(f'MyLight {reason}。') from None
    finally:
        if temporary:
            await link.close()


async def _check(*, initial=False):
    start = perf_counter()
    try:
        auto = settings.mylight_auto_start
        if initial and not isinstance(auto, bool):
            logger.warning('[MyLight] MYLIGHT_AUTO_START 无效，已禁用自动启动，请填写 true 或 false。')
        if initial and auto is True and _tunnel:
            await _tunnel.ensure(endpoint())
            await service_manager.start(_tunnel, lambda: catalog(probe=True))
        else:
            if initial and auto is True:
                logger.warning('[MyLight] 自动启动需要开启 MYLIGHT_SSH_ENABLED，当前仅检查 HTTP。')
            await catalog(probe=True)
        logger.success('[MyLight] 信号控制服务连接成功，GET /v1/algorithms HTTP 200，耗时 {:.2f} 秒',
                       perf_counter()-start)
    except (RuntimeError, ValueError) as exc:
        logger.warning('[MyLight] 服务检查未通过，{} 其他 SUMO 功能仍可使用。',exc)
    except Exception as exc:
        logger.error('[MyLight] 服务检查异常，类型={}，其他 SUMO 功能仍可使用。',type(exc).__name__)


async def _monitor():
    await _startup
    while _tunnel:
        generation = _tunnel.generation
        # After exhausted retries only a new business request triggers another connection.
        connected = _tunnel.connected
        while _tunnel.generation == generation and (not connected or _tunnel.connected):
            await asyncio.sleep(1)
        await _check()


@asynccontextmanager
async def connection_lifespan():
    global _tunnel, _startup
    if not settings.mylight_base_url.strip() and not settings.mylight_ssh_enabled:
        logger.info('[MyLight] 未配置 MYLIGHT_BASE_URL，跳过信号控制服务检查。')
        yield
        return
    _tunnel = Tunnel() if settings.mylight_ssh_enabled else None
    logger.info('[MyLight] 正在检查信号控制服务，SSH 自动转发={}',bool(_tunnel))
    _startup = asyncio.create_task(_check(initial=True), name='mylight-startup')
    monitor = asyncio.create_task(_monitor(),name='mylight-monitor')
    try:
        yield
    finally:
        monitor.cancel()
        _startup.cancel()
        await asyncio.gather(monitor, _startup, return_exceptions=True)
        _startup = None
        if _tunnel:
            await _tunnel.close()
            _tunnel = None


async def request(http, path, method='GET', *, attempts=3, download=None, **kwargs):
    for attempt in range(attempts):
        try:
            if download is not None:
                # Restart a partial download of the same job, never resubmit the simulation.
                async with http.stream('GET', path) as response:
                    response.raise_for_status()
                    download.seek(0)
                    download.truncate()
                    async for chunk in response.aiter_bytes():
                        if download.tell()+len(chunk) > MAX_BYTES:
                            raise ValueError('MyLight 结果包超出下载限制。')
                        download.write(chunk)
                return
            response = await http.request(method, path, **kwargs)
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError:
                raise RuntimeError('MyLight 返回的响应格式无效。') from None
            if not isinstance(data, dict):
                raise RuntimeError('MyLight 返回的响应格式无效。')
            return data
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt+1 == attempts or (isinstance(exc,httpx.HTTPStatusError)
                                and exc.response.status_code not in (502,503,504)):
                raise
            logger.warning('[MyLight] {} 请求暂时失败，第 {} 次重试', method, attempt+1)
            await asyncio.sleep(attempt+1)


async def catalog(*, probe=False, link=None):
    if not probe and _startup and not _startup.done():
        # One user's cancellation must not interrupt startup for other requests.
        await asyncio.shield(_startup)
    async with client(link) as http:
        data = await request(http, 'v1/algorithms', attempts=1 if probe else 3)
    try:
        items = TypeAdapter(list[Algorithm]).validate_python(data.get('algorithms'))
    except ValidationError:
        raise ValueError('MyLight 算法目录格式错误。') from None
    available = {a.id:a for a in items if a.enabled}
    if len({a.id for a in items}) != len(items) or available.keys() & {'all','recommend'}:
        raise ValueError('MyLight 算法编号重复或与选择命令冲突。')
    if not available:
        raise ValueError('MyLight 已接通，但当前没有可用算法。')
    if len(available) < 2:
        raise ValueError('MyLight 当前可用算法不足两种，无法对比。')
    logger.info('[MyLight] 已发现 {} 种可用算法 {}',len(available),', '.join(available))
    return available


async def wait_for_results(http, path, counts, seeds, notify):
    total = len(seeds)
    cursor = 0
    while True:
        status = await request(http, path)
        state = status.get('status')
        if state not in ('queued','running','succeeded'):
            if state == 'cancelled':
                raise RuntimeError('MyLight 评测已在远端取消。')
            raise RuntimeError(FAILURES.get(status.get('code'), 'MyLight 评测未成功，请核查远程日志。'))
        batch = await request(http, f'{path}/events?after={cursor}')
        for event in batch['events']:
            seq = event['seq']
            if type(seq) is not int or seq <= cursor:
                continue
            key = event.get('algorithm_id')
            done = event.get('completed')
            if key is not None and key not in counts:
                raise ValueError('MyLight 进度与本次算法不匹配。')
            if event.get('seed') is not None and event['seed'] not in seeds:
                raise ValueError('MyLight 进度中的随机种子与请求不一致。')
            if key and done is not None:
                if type(done) is not int or not counts[key] <= done <= total or event.get('total') != total:
                    raise ValueError('MyLight 评测进度异常。')
                counts[key] = done
            cursor = seq
            # Only public, single-line stage descriptions. Never forward raw tracebacks or paths.
            message = event.get('message','')
            if re.fullmatch(r'[\w ，。；、：%（）()·\-+.]{1,140}',message) and not re.search(
                    r'token|password|secret|bearer|api_key',message,re.I):
                await notify(message)
        if batch.get('next_seq') != cursor:
            raise ValueError('MyLight 进度游标异常。')
        if state == 'succeeded':
            counts.update(dict.fromkeys(counts, total))
            return
        await asyncio.sleep(2)


async def evaluate(params, files, archive, counts, notify):
    spec = dict(scene_mode='external', algorithms=params.strategies, seeds=params.seeds,
                begin=params.begin, end=params.end, replay_seed=params.seeds[0], export_tls=True)
    token = uuid4().hex
    async with client() as http:
        path = None
        finished = downloaded = False
        start = perf_counter()
        try:
            with ExitStack() as stack:
                upload = {k:(name, stack.enter_context(files[k].open('rb')), 'application/xml')
                          for k,name in [('network','network.net.xml'),('routes','traffic.rou.xml'),
                                         ('stops','stops.add.xml')] if k in files}
                submission = asyncio.create_task(request(http, 'v1/evaluations', 'POST', files=upload,
                    data={'parameters':json.dumps(spec)}, headers={'Idempotency-Key':token}))
                try:
                    created = await asyncio.shield(submission)
                except asyncio.CancelledError:
                    # The server may already have accepted the upload. Collect its handle for DELETE.
                    try:
                        receipt = await asyncio.wait_for(submission, timeout=5)
                        if re.fullmatch(r'[a-zA-Z0-9_-]{1,96}', receipt.get('job_id','')):
                            job = receipt['job_id']
                            path = 'v1/evaluations/'+job
                    except (TimeoutError, httpx.HTTPError, RuntimeError, TypeError):
                        logger.warning('[MyLight] 取消时未收到任务编号 request={}', token)
                    raise
            job = created['job_id']
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,96}',job):
                raise ValueError('MyLight 评测编号无效。')
            path = 'v1/evaluations/'+job
            submitted = perf_counter()
            logger.info('[MyLight] job={} 策略={} 种子={} 上传提交耗时={:.3f}s',
                        job,params.strategies,spec['replay_seed'],submitted-start)
            await notify('路网和车流已上传，等待各策略完成单次评测。')
            await wait_for_results(http, path, counts, params.seeds, notify)
            finished = True
            await notify('远端评测完成，正在下载结果。')
            ready = perf_counter()
            with archive.open('xb') as out:
                await request(http,path+'/results',download=out)
            end = perf_counter()
            downloaded = True
            timing = dict(total_seconds=end-start, submit_seconds=submitted-start,
                          wait_seconds=ready-submitted, download_seconds=end-ready)
            logger.info('[MyLight] job={} 远程调用耗时（秒）{}', job, timing)
            return job, timing
        except (KeyError, TypeError, AttributeError):
            raise ValueError('MyLight 评测响应缺少字段或类型错误。') from None
        finally:
            if path and not finished:
                try:
                    response = await http.delete(path, timeout=5)
                    response.raise_for_status()
                    logger.info('[MyLight] 已请求停止 job={}', job)
                except (httpx.HTTPError,TunnelError) as exc:
                    logger.warning('[MyLight] 未确认远程取消 job={} 原因={}', job, type(exc).__name__)
            if not downloaded:
                logger.info('[MyLight] 调用中止 request={} 已耗时={:.3f}s', token, perf_counter()-start)
