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

MAX_BYTES = 1024**3
FAILURES = {
    'scene_incompatible': 'MyLight 无法为当前路网构建可用的相位或模型输入，请核对路网。',
    'algorithm_unavailable': '所选算法已不可用，请重新选择。',
    'invalid_demand': 'MyLight 无法加载本次车流，请核对路网及配套文件。',
}


@asynccontextmanager
async def client():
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
    headers = {}
    if settings.mylight_api_key:
        headers['Authorization'] = 'Bearer ' + settings.mylight_api_key
    try:
        async with httpx.AsyncClient(base_url=url, headers=headers, trust_env=False,
                                     timeout=httpx.Timeout(settings.http_timeout_seconds, connect=6)) as http:
            yield http
    except httpx.HTTPStatusError as exc:
        logger.warning('[MyLight] 请求失败 HTTP {}', exc.response.status_code)
        raise RuntimeError(f'MyLight 服务请求失败（HTTP {exc.response.status_code}），请检查服务配置及评测日志。') from None
    except httpx.HTTPError as exc:
        logger.warning('[MyLight] 连接失败 {}', type(exc).__name__)
        raise RuntimeError('MyLight 连接失败，请检查远程服务或 SSH 隧道。') from None


async def request(http, path, method='GET', **kwargs):
    for attempt in range(3):
        try:
            response = await http.request(method, path, **kwargs)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt == 2 or (isinstance(exc,httpx.HTTPStatusError)
                                and exc.response.status_code not in (502,503,504)):
                raise
            logger.warning('[MyLight] {} 请求暂时失败，第 {} 次重试', method, attempt+1)
            await asyncio.sleep(attempt+1)
        except ValueError:
            raise RuntimeError('MyLight 返回的响应格式无效。') from None


async def catalog():
    async with client() as http:
        data = await request(http, 'v1/algorithms')
    try:
        items = TypeAdapter(list[Algorithm]).validate_python(data.get('algorithms'))
    except ValidationError:
        raise ValueError('MyLight 算法目录格式错误。') from None
    available = {a.id:a for a in items if a.enabled}
    if len({a.id for a in items}) != len(items) or available.keys() & {'all','recommend'}:
        raise ValueError('MyLight 算法编号重复或与选择命令冲突。')
    if len(available) < 2:
        raise ValueError('MyLight 当前可用算法不足两种，无法对比。')
    logger.info('[MyLight] 已发现 {} 种可用算法', len(available))
    return available


async def wait_for_results(http, path, counts, total, notify):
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
                        job,params.strategies,len(params.seeds),submitted-start)
            await notify('路网和车流已上传，等待远端评测。')
            await wait_for_results(http, path, counts, len(params.seeds), notify)
            finished = True
            await notify('远端评测完成，正在下载结果。')
            ready = perf_counter()
            async with http.stream('GET', path+'/results') as response:
                response.raise_for_status()
                with archive.open('xb') as out:
                    async for chunk in response.aiter_bytes():
                        if out.tell()+len(chunk) > MAX_BYTES:
                            raise ValueError('MyLight 结果包超出下载限制。')
                        out.write(chunk)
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
                except httpx.HTTPError as exc:
                    logger.warning('[MyLight] 未确认远程取消 job={} 原因={}', job, type(exc).__name__)
            if not downloaded:
                logger.info('[MyLight] 调用中止 request={} 已耗时={:.3f}s', token, perf_counter()-start)
