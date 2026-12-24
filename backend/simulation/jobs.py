"""Durable jobs for one application process; not a distributed worker queue."""
import asyncio
import contextlib
import hashlib
import json
from datetime import datetime
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.persistence.models.job_record import JobRecord
from backend.persistence.models.network_record import NetworkRecord
from backend.simulation.resources import JobConflictError, ResourceAccess, job_view, owner_key
from backend.simulation.worker import Worker
from backend.simulation.output_paths import OutputStore
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import job_label
from backend.simulation.network_operations import NetworkOperations
from backend.simulation.traffic_operations import TrafficOperations


class NetworkJobManager(TrafficOperations, NetworkOperations, ResourceAccess, Worker):
    def __init__(self, session_factory, workspace_root: Path, skill_runtime, max_concurrent: int = 1):
        if not isinstance(max_concurrent, int) or max_concurrent < 1:
            raise ValueError("max_concurrent must be a positive integer")
        self.session_factory = session_factory
        self.workspace_root = Path(workspace_root).resolve()
        self.output_store = OutputStore(self.workspace_root)
        self.skill_runtime = skill_runtime
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._lock = asyncio.Lock()
        self._tasks = {}
        self._evaluations = {}
        self._background_tasks = {}
        self._background_semaphore = asyncio.Semaphore(1)
        self._events = {}
        self._started = False
        self._closing = False

    async def submit_network(self, owner_id: str, parameters: dict, request_id: str, session_id: str) -> dict:
        import re
        if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session_id):
            raise ValueError('Invalid session identifier')
        key = owner_key(owner_id)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 512:
            raise ValueError("request_id must be a non-empty string of at most 512 characters")
        if not isinstance(parameters, dict):
            raise ValueError("parameters must be an object")
        parameters = dict(parameters)
        parameters['session_id']=session_id
        explicit_output = parameters.pop('output_dir', None)
        network_type = parameters.get('network_type', 'real')
        if network_type not in {'real', 'simplified', 'edited','traffic','experiment'}:
            raise ValueError('Unknown network type')
        def check(value):
            if isinstance(value, str) and (Path(value).is_absolute() or PureWindowsPath(value).is_absolute()):
                raise ValueError("Network parameters cannot contain absolute file paths")
            if isinstance(value, dict):
                for name, child in value.items():
                    if name.lower() in {"output_dir", "output_path", "workspace_root", "cwd"}:
                        raise ValueError("Output paths are managed by the job manager")
                    check(child)
            if isinstance(value, list):
                for child in value:
                    check(child)
        check(parameters)
        if explicit_output is not None:
            parameters['output_dir'] = str(Path(explicit_output).expanduser().resolve())
        encoded = json.dumps(parameters, ensure_ascii=False, sort_keys=True, allow_nan=False)
        request_key = hashlib.sha256((session_id+':').encode('utf-8')+request_id.encode("utf-8")).hexdigest()
        async with self._lock:
            if not self._started or self._closing:
                raise JobConflictError("Job manager is not running")
            async with self.session_factory() as session:
                existing = await session.scalar(select(JobRecord).where(
                    JobRecord.owner_id == key, JobRecord.request_key == request_key))
                if existing:
                    return self._same_request(existing, request_id, encoded)
                job_id, network_id = str(uuid4()), str(uuid4())
                binding = None
                if explicit_output is not None:
                    from backend.simulation.output_paths import OutputDirectoryError
                    try:
                        directory, binding = self.output_store.allocate_custom(owner_id, explicit_output, network_id)
                    except OSError as exc:
                        logger.warning('[目录准备] 无法使用指定输出位置，原因 {}', str(exc))
                        raise OutputDirectoryError(str(exc)) from exc
                else:
                    from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
                    state = await DialogueStateRepository(session).load(owner_id)
                    selected = next((s for s in state.sessions if s.session_id == session_id), None)
                    if state.sessions and not selected:
                        raise ValueError('会话已删除，请重新选择会话。')
                    # Standalone manager calls without a dialogue use their scoped run identifier.
                    directory = self.output_store.allocate(owner_id, selected.output_folder if selected else session_id)
                logger.debug('[输出目录] 已校验输出位置，类型 {}，目录 {}', network_type, directory)
                now = datetime.utcnow()
                job = JobRecord(id=job_id, owner_id=key, request_key=request_key,
                    request_id=request_id, network_id=network_id, status="PENDING",
                    progress="queued", parameters_json=encoded, created_at=now, updated_at=now)
                network = NetworkRecord(id=network_id, owner_id=key, job_id=job_id,
                    status="PENDING", parameters_json=encoded,
                    metadata_json=json.dumps({'user_id': owner_id, **({'_output_binding': binding} if binding else {})}),
                    artifacts_json="{}", output_dir=str(directory), created_at=now, updated_at=now)
                session.add_all([job, network])
                try:
                    await session.flush()
                    response = job_view(job)
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    with contextlib.suppress(OSError):
                        if binding is None:
                            directory.rmdir()  # Never remove user-provided directories.
                    existing = await session.scalar(select(JobRecord).where(
                        JobRecord.owner_id == key, JobRecord.request_key == request_key))
                    if existing is None:
                        raise
                    return self._same_request(existing, request_id, encoded)
                except Exception:
                    await session.rollback()
                    with contextlib.suppress(OSError):
                        if binding is None:
                            directory.rmdir()
                    raise
            self._events[job_id] = asyncio.Event()
            logger.bind(job_id=job_id, session_id=session_id).info(
                '[任务提交] {}已加入队列，将使用{}目录保存结果。', job_label(parameters),
                '用户指定' if explicit_output else '会话默认')
            task = asyncio.create_task(self._run(job_id), name=f"network-job-{job_id}")
            self._tasks[job_id] = task
            task.add_done_callback(lambda done: self._task_done(job_id, done))
            return response

    @staticmethod
    def _same_request(row, request_id, encoded):
        if row.request_id != request_id or row.parameters_json != encoded:
            raise JobConflictError("request_id already belongs to a job with different parameters")
        return job_view(row)

    async def _job_views(self, owner_id, session_id, job_id=None):
        # Return the actual output location only to the owning user/session.
        key = owner_key(owner_id)
        quality = func.json_unquote(func.json_extract(NetworkRecord.metadata_json, '$.quality_status'))
        edit = func.json_extract(NetworkRecord.metadata_json, '$.edit_result')
        query = (select(JobRecord, NetworkRecord.output_dir, quality, edit)
                 .outerjoin(NetworkRecord, (NetworkRecord.id == JobRecord.network_id) &
                            (NetworkRecord.owner_id == key))
                 .where(JobRecord.owner_id == key).order_by(JobRecord.created_at.desc()))
        if job_id is not None:
            query = query.where(JobRecord.id == job_id)
        async with self.session_factory() as session:
            rows = (await session.execute(query)).all()
            return [job_view(row, directory, rating, json.loads(result) if isinstance(result,str) else result,
                             self._evaluations.get(row.id))
                    for row,directory,rating,result in rows
                    if session_id is None or json.loads(row.parameters_json).get('session_id') == session_id]

    async def get_job(self, owner_id, job_id,session_id=None) -> dict | None:
        views = await self._job_views(owner_id,session_id,job_id)
        return views[0] if views else None

    async def list_jobs(self, owner_id,session_id=None) -> list:
        return await self._job_views(owner_id, session_id)

    async def cancel_job(self, owner_id, job_id,session_id=None) -> dict | None:
        async with self._lock:
            async with self.session_factory() as session:
                job = await session.scalar(select(JobRecord).where(
                    JobRecord.id == job_id, JobRecord.owner_id == owner_key(owner_id)))
                if job is None or (session_id is not None and json.loads(job.parameters_json).get('session_id')!=session_id):
                    return None
                if job.status != "CANCELED":
                    if job.status not in ("PENDING", "RUNNING"):
                        raise JobConflictError("A completed job cannot be canceled")
                    job.status, job.progress = "CANCELED", "canceled"
                    job.updated_at = job.finished_at = datetime.utcnow()
                    network = await session.get(NetworkRecord, job.network_id)
                    network.status, network.updated_at = "CANCELED", job.updated_at
                await session.commit()
                event, task = self._events.get(job_id), self._tasks.get(job_id)
                if event:
                    event.set()
                if task and not task.cancelling():
                    task.cancel()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await self._finish(job_id, 'CANCELED', 'canceled')
        logger.bind(job_id=job_id, session_id=session_id or '-').info('[任务取消] 后台任务已停止，取消状态已登记。')
        return await self.get_job(owner_id, job_id)
