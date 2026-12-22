"""Local, session-scoped NetEdit viewers. Only typed navigation is forwarded."""

import asyncio
import math
import secrets
import sys
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.api.dependencies import get_job_manager
from backend.api.identity import validated_owner
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.netedit_view import NativeView
from backend.skill_runtime.visualization_models import VisualizationRequest
from backend.simulation import JobConflictError


def local(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    hosts = {'localhost', '127.0.0.1', '::1'}
    origin = request.headers.get('origin')
    if (
        not request.client
        or request.client.host not in hosts
        or request.url.hostname not in hosts
        or (origin and urlsplit(origin).hostname not in hosts)
    ):
        raise HTTPException(403, '仅允许本机使用 NetEdit 预览。')
    if sys.platform != 'win32':
        raise HTTPException(503, '当前 NetEdit 实时预览需要 Windows 桌面。')


router = APIRouter(prefix='/api/netedit', dependencies=[Depends(local)])
_views = {}
_lock = asyncio.Lock()


class Navigation(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    token: str = Field(min_length=32, max_length=96)
    zoom: int = Field(default=0, ge=-6, le=6)
    dx: float = Field(default=0, ge=-0.48, le=0.48)
    dy: float = Field(default=0, ge=-0.48, le=0.48)
    close: bool = False


class Preview:
    def __init__(self, owner, session):
        self.scope = (owner, session)
        self.items = []
        self.lock = asyncio.Lock()
        self.started = self.last = time.monotonic()
        self.live = False
        self.timer = None

    async def dispose(self):
        if self.timer and self.timer is not asyncio.current_task():
            self.timer.cancel()
        async with self.lock:
            for view in self.items:
                try:
                    await asyncio.to_thread(view.close)
                except Exception:
                    logger.exception('释放 NetEdit 窗口失败')
            self.items.clear()

    async def expire(self, token):
        while time.monotonic() - self.last < 35:
            await asyncio.sleep(5)
        if _views.pop(token, None):
            await self.dispose()


async def close_all():
    for token in list(_views):
        if preview := _views.pop(token, None):
            await preview.dispose()


def targets(params, data):
    ids = set(data['selected_edges'])
    if data.get('changes'):
        change = data['changes']
        ids.update(params.get('edge_ids', []))
        ids.update(change['deleted_edges'])
        ids.update(change['added_edges'])
        for link in params.get('connections', []):
            ids.update((link['from_edge'], link['to_edge']))
        if not ids:
            ids.update(change['changed_edges'])
    return ids


def scene(data, ids, junctions, lanes):
    selection = set()
    points = []
    for edge in data['edges']:
        if edge['id'] in ids:
            selection.add('edge:' + edge['id'])
            points.extend(edge['shape'])
        for lane in edge['lanes']:
            if lane['id'] in lanes:
                selection.add('lane:' + lane['id'])
    for node in data['junctions']:
        if node['id'] in junctions:
            selection.add('junction:' + node['id'])
            points.append((node['x'], node['y']))
    if any('\n' in s or '\r' in s for s in selection):
        raise ValueError('路网对象编号无效。')
    return selection, points


def viewport(points, bounds):
    if not points:
        return None
    xs, ys = zip(*points)
    size = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
    zoom = 70 * size / max(max(xs) - min(xs), max(ys) - min(ys), 50)
    if not math.isfinite(zoom):
        raise ValueError('预览范围无效。')
    return dict(x=(min(xs) + max(xs)) / 2, y=(min(ys) + max(ys)) / 2, zoom=max(100, zoom))


def route_selections(data, index):
    groups = data['route_view']['groups']
    if not 0 <= index < len(groups):
        raise ValueError('请选择有效的路线组。')
    group = groups[index]
    paths = [set(group[k]) for k in ('before', 'after') if group[k]]
    if not paths:
        raise ValueError('该组只有起终点，尚无确定路线。')
    return paths


@router.post('/open/{network_id}')
async def open_view(
    network_id: str,
    body: VisualizationRequest,
    session_id: str,
    background: bool = False,
    focus: bool = True,
    detail: bool = False,
    user_id: str = Depends(validated_owner),
    manager=Depends(get_job_manager),
    route_index: int = 0,
):
    token = secrets.token_urlsafe(32)
    preview = Preview(user_id, session_id)
    async with _lock:
        if len(_views) >= 4:
            raise HTTPException(429, '预览窗口已满，请关闭不再使用的预览。')
        _views[token] = preview
    try:
        from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository

        async with manager.session_factory() as session:
            state = await DialogueStateRepository(session).load(user_id)
        state.select_session(session_id)
        data = await manager.visualize_network(
            user_id, network_id, body.model_dump(exclude_none=True), session_id
        )
        row = await manager.get_network(user_id, network_id, session_id=session_id)
        params = row['parameters']
        ids = targets(params, data)
        scenes = [(network_id, data, data['source_sha256'])]
        if 'before' in data:
            scenes.insert(
                0,
                (
                    body.other_network_id or params.get('parent_network_id'),
                    data['before'],
                    data['before_sha256'],
                ),
            )
        if 'route_view' in data:
            paths = route_selections(data, route_index)
            ids = set.union(*paths)
            scenes *= len(paths)
            parts = [scene(data, path, set(), set()) for path in paths]
        else:
            parts = [
                scene(net, ids, set(body.junction_ids), set(body.lane_ids or params.get('lane_ids', [])))
                for _, net, _ in scenes
            ]
        points = [p for _, ps in parts for p in ps]
        if detail and len(ids) == 1:
            # Both views must share a world-coordinate anchor, including after a lane change.
            edge = next((e for e in data['edges'] if e['id'] in ids), None)
            if edge and edge['shape']:
                x, y = edge['shape'][-1]
                points = [(x - 46, y - 46), (x + 46, y + 46)]
        box = viewport(points, data['bounds']) if focus else None
        for (nid, net, digest), (selection, _) in zip(scenes, parts):
            file = await manager.artifact(user_id, nid, 'network', session_id=session_id)
            poly = await manager.artifact(user_id, nid, 'poly', session_id=session_id) if background else None
            if not file:
                raise ValueError('路网文件不可用。')
            preview.items.append(await asyncio.to_thread(NativeView, file, digest, selection, box, poly))
        preview.started = preview.last = time.monotonic()
        preview.timer = asyncio.create_task(preview.expire(token))
        logger.bind(session_id=session_id).info(
            '[路网预览] 网页原生预览已启动，NetEdit 窗口 {} 个，高亮道路 {} 条。', len(scenes), len(ids))
        return {'token': token, 'count': len(scenes), 'targets': sorted(ids)}
    except BaseException as exc:
        _views.pop(token, None)
        await preview.dispose()
        if isinstance(exc, asyncio.CancelledError):
            raise
        logger.bind(session_id=session_id).exception('[路网预览] NetEdit 启动或首次画面读取失败')
        if isinstance(exc, (LookupError, ValueError, JobConflictError)):
            raise HTTPException(409, str(exc)) from exc
        raise HTTPException(503, '无法启动 NetEdit，请检查本机 SUMO 环境及后台日志。') from exc


@router.post('/frame')
async def update(body: Navigation, session_id: str, user_id: str = Depends(validated_owner)):
    view = _views.get(body.token)
    if not view or view.scope != (user_id, session_id):
        raise HTTPException(404, '预览不存在或已关闭。')
    if body.close:
        _views.pop(body.token, None)
        await view.dispose()
        return {'closed': True}
    async with view.lock:
        view.last = time.monotonic()
        try:
            action = body if body.zoom or body.dx or body.dy else None
            frames = await asyncio.gather(
                *(asyncio.to_thread(item.frame, action) for item in view.items), return_exceptions=True
            )
            for f in frames:
                if isinstance(f, BaseException):
                    raise f
            if not frames or not all(frames):
                if time.monotonic() - view.started > 90 and not view.live:
                    raise ValueError('NetEdit 未能显示路网，请检查桌面及路网文件。')
                return {'frames': []}
            view.live = True
            return {'frames': frames}
        except Exception as exc:
            logger.bind(session_id=session_id).exception('[路网预览] NetEdit 窗口画面读取失败')
            _views.pop(body.token, None)
            asyncio.create_task(view.dispose())
            raise HTTPException(503, '无法获取 NetEdit 视图，请重新打开预览。') from exc
