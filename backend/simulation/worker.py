import asyncio
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update

from backend.model.job_record import JobRecord
from backend.model.network_record import NetworkRecord
from backend.simulation.resources import public_metadata, safe_text
from backend.infrastructure.artifacts import write_manifest
from backend.infrastructure.logging import logger


class Worker:
    async def start(self):
        async with self._lock:
            if self._started:
                return
            self.workspace_root.mkdir(parents=True, exist_ok=True)
            await self._interrupt("FAILED", "interrupted", "Application stopped before job completion")
            self._started, self._closing = True, False

    async def close(self):
        async with self._lock:
            self._closing = True
            tasks = list(self._tasks.values())
            for event in self._events.values():
                event.set()
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        async with self._lock:
            await self._interrupt("CANCELED", "canceled", "Application shutdown")
            self._started = False

    async def _interrupt(self, status, progress, error):
        now = datetime.utcnow()
        async with self.session_factory() as session:
            jobs = (await session.scalars(select(JobRecord).where(
                JobRecord.status.in_(("PENDING", "RUNNING", "CANCELED"))))).all()
            for job in jobs:
                network = await session.get(NetworkRecord, job.network_id)
                if job.status == 'CANCELED':
                    # The SQL cancellation can commit before the process exits or
                    # its manifest is written. Recover that window without changing time.
                    if network is not None:
                        network.status, network.updated_at = job.status, job.updated_at
                        try:
                            self._write_job_manifest(job, network)
                        except (OSError, ValueError, TypeError):
                            logger.exception('Unable to recover canceled manifest for job {}', job.id)
                    continue
                job.status, job.progress, job.error = status, progress, error
                job.updated_at = job.finished_at = now
                if network is not None:
                    network.status, network.updated_at = status, now
                    try:
                        self._write_job_manifest(job, network)
                    except (OSError, ValueError, TypeError):
                        logger.exception('Unable to reconcile interrupted manifest for job {}', job.id)
            await session.execute(update(NetworkRecord).where(NetworkRecord.status.in_(("PENDING", "RUNNING")))
                .values(status=status, updated_at=now))
            await session.commit()

    def _task_done(self, job_id, task):
        self._tasks.pop(job_id, None)
        self._events.pop(job_id, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Network worker {} failed to persist its final state ({})",
                         job_id, type(task.exception()).__name__)

    async def _run(self, job_id):
        with logger.contextualize(job_id=job_id):
            logger.info('Network job started')
            await self._execute(job_id)

    async def _execute(self, job_id):
        try:
            async with self._semaphore:
                async with self._lock:
                    async with self.session_factory() as session:
                        job = await session.get(JobRecord, job_id)
                        if job is None or job.status != "PENDING":
                            return
                        network = await session.get(NetworkRecord, job.network_id)
                        stored_metadata = json.loads(network.metadata_json)
                        binding = stored_metadata.get('_output_binding')
                        directory = self.output_store.resolve(job.owner_id, network.id, network.output_dir, binding)
                        parameters = json.loads(job.parameters_json)
                        network_type = parameters.pop('network_type', 'real')
                        session_id=parameters.pop('session_id',None)
                        parameters.pop('output_dir', None)
                        skill_name = {'real': 'real-network-generation-skill', 'simplified': 'simplified-network-generation-skill',
                                      'edited': 'network-edit-skill'}[network_type]
                        parent_id = parameters.pop('parent_network_id', None)
                        job.status, job.progress = "RUNNING", "preparing"
                        job.started_at = job.updated_at = datetime.utcnow()
                        network.status, network.updated_at = "RUNNING", job.updated_at
                        await session.commit()
                if not directory.is_dir():
                    raise ValueError('Reserved output directory is missing')
                if network_type == 'edited':
                    # Resolve the owner-bound source again at execution, never accept a client path.
                    source = await self.artifact(stored_metadata['sender_id'], parent_id, 'network')
                    if source is None:
                        raise ValueError('Source network is unavailable')
                    parameters['source_file'] = str(source)
                    catalog = await self.source_catalog(stored_metadata['sender_id'],parent_id)
                    parameters['name_overlay'] = {eid:{'name':detail['name'],'aliases':detail['aliases']}
                        for eid in catalog.edges if (detail:=catalog.road_details([eid])['matches'][0])['name']
                        and any(e['source']=='verified_overlay' for e in detail['name_sources'])}
                async def progress(stage, *args, **kwargs):
                    logger.info('Network progress stage={}', stage)
                    async with self._lock:
                        async with self.session_factory() as session:
                            await session.execute(update(JobRecord).where(
                                JobRecord.id == job_id, JobRecord.status == "RUNNING").values(
                                progress=safe_text(stage, self.workspace_root)[:255], updated_at=datetime.utcnow()))
                            await session.commit()
                options = ({'manifest_name': binding['manifest_name'], 'allow_existing_output': True} if binding else {})
                result = await self.skill_runtime.invoke(skill_name, parameters,
                    directory, cancel_event=self._events[job_id], progress=progress, **options)
                if self._events[job_id].is_set():
                    raise asyncio.CancelledError()
                validated = (getattr(result, "validated", False) is True
                             or result.metadata.get("validated") is True)
                if not validated:
                    raise ValueError("Skill output was not validated")
                artifacts = {}
                for kind in ("network", "osm", "metadata", "log"):
                    raw = result.artifacts.get(kind)
                    if raw is None:
                        if kind == "log" or (kind == 'osm' and network_type in {'simplified','edited'}):
                            continue
                        raise ValueError(f"Required artifact is missing: {kind}")
                    path = Path(raw)
                    path = (directory / path).resolve() if not path.is_absolute() else path.resolve()
                    if (not path.is_relative_to(directory) or not path.is_file()
                            or (kind != "log" and path.stat().st_size == 0)):
                        raise ValueError(f"Invalid or missing artifact: {kind}")
                    artifacts[kind] = path.relative_to(directory).as_posix()
                await self._finish(job_id, "SUCCESS", "completed", result=(artifacts, {**result.metadata, 'network_type': network_type}))
        except asyncio.CancelledError:
            await self._finish(job_id, "CANCELED", "canceled")
            raise
        except Exception as exc:
            logger.exception('Network job {} failed', job_id)
            await self._finish(job_id, "FAILED", "failed",
                               error=safe_text(f'{type(exc).__name__}: {exc}', self.workspace_root))

    async def _finish(self, job_id, status, progress, error=None, result=None):
        async with self._lock:
            async with self.session_factory() as session:
                job = await session.get(JobRecord, job_id)
                if job is None or (job.status not in ("PENDING", "RUNNING")
                                   and not (job.status == status == 'CANCELED')):
                    return
                network = await session.get(NetworkRecord, job.network_id)
                if job.status == status == 'CANCELED':
                    try:
                        self._write_job_manifest(job, network)
                    except (OSError, ValueError, TypeError):
                        logger.exception('Unable to reconcile canceled manifest for job {}', job.id)
                    return  # Reconciliation must not change the original terminal timestamps.
                now = datetime.utcnow()
                sender_id = json.loads(network.metadata_json).get('sender_id')
                if result:
                    artifacts, metadata = result
                    network.artifacts_json = json.dumps(artifacts)
                    old_metadata = json.loads(network.metadata_json)
                    network.metadata_json = json.dumps({**public_metadata(metadata),
                        **({'_output_binding': old_metadata['_output_binding']} if old_metadata.get('_output_binding') else {})}, allow_nan=False)
                job.status, job.progress, job.error = status, progress, error
                job.updated_at = job.finished_at = now
                network.status, network.updated_at = status, now
                try:
                    self._write_job_manifest(job, network, sender_id)
                except (OSError, ValueError, TypeError):
                    if status == 'SUCCESS':
                        raise  # A required manifest must finalize before publishing success.
                    logger.exception('Unable to update manifest for job {}', job_id)
                await session.commit()
                logger.info('Network job finished id={} status={} stage={}', job_id, status, progress)

    def _write_job_manifest(self, job, network, sender_id=None):
        binding = json.loads(network.metadata_json).get('_output_binding')
        directory = self.output_store.resolve(job.owner_id, network.id, network.output_dir, binding)
        filename = binding['manifest_name'] if binding else 'manifest.json'
        path = directory / filename
        if path.is_symlink():
            raise ValueError('Manifest must not be a symbolic link')
        manifest = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        if not isinstance(manifest, dict):
            raise ValueError('Manifest must contain a JSON object')
        if binding and path.is_file() and (manifest.get('run_stamp') != binding['run_stamp']
                or manifest.get('job_id', job.id) != job.id):
            raise ValueError('Custom manifest belongs to another writer')
        if binding:
            manifest['run_stamp'] = binding['run_stamp']
        manifest.update(job_id=job.id, network_id=network.id, owner_id=job.owner_id,
                        status=job.status, progress=job.progress, error=job.error,
                        parameters=json.loads(job.parameters_json),
                        created_at=job.created_at.isoformat() + 'Z',
                        finished_at=job.finished_at.isoformat() + 'Z' if job.finished_at else None)
        sender_id = sender_id if sender_id is not None else json.loads(network.metadata_json).get('sender_id')
        if sender_id is not None:
            manifest['sender_id'] = sender_id
        write_manifest(directory, manifest, filename)
