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


def _publish_layer(source,destination):
    """Publish only complete bytes; do not replace an unrelated existing file."""
    import os,tempfile
    content=Path(source).read_bytes()
    if destination.exists():
        if destination.is_symlink() or destination.read_bytes()!=content:
            raise ValueError('Existing background artifact conflicts with prepared layer')
        return
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent,prefix='.background-',suffix='.tmp',delete=False) as stream:
            temporary=Path(stream.name);stream.write(content);stream.flush();os.fsync(stream.fileno())
        # Same-volume hard link is atomic and cannot overwrite another writer.
        os.link(temporary,destination)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


class Worker:
    async def start(self):
        async with self._lock:
            if self._started:
                return
            self.workspace_root.mkdir(parents=True, exist_ok=True)
            await self._interrupt("FAILED", "interrupted", "Application stopped before job completion")
            self._started, self._closing = True, False
        # Resume pending background checkpoints without creating public jobs.
        async with self.session_factory() as session:
            rows=(await session.scalars(select(NetworkRecord).where(NetworkRecord.status=='SUCCESS'))).all()
            for row in rows:
                if json.loads(row.metadata_json).get('_background',{}).get('status')=='pending':
                    self._schedule_background(row.id)

    async def close(self):
        async with self._lock:
            self._closing = True
            tasks = list(self._tasks.values())
            background_tasks=list(self._background_tasks.values())
            for event in self._events.values():
                event.set()
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
            for task in background_tasks:task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*background_tasks,return_exceptions=True)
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

    def _schedule_background(self,network_id):
        if self._closing or network_id in self._background_tasks:return
        task=asyncio.create_task(self._prepare_background(network_id),name='background-'+network_id)
        self._background_tasks[network_id]=task
        def done(completed):
            self._background_tasks.pop(network_id,None)
            if not completed.cancelled() and completed.exception():
                logger.opt(exception=completed.exception()).error('Background supervisor failed network={} road_unaffected=True',network_id)
        task.add_done_callback(done)

    async def _prepare_background(self,network_id):
        """Background work never occupies the road worker or changes road/job status."""
        import hashlib,tempfile
        from backend.skill_runtime.models import SkillResult
        from backend.infrastructure.sumo.background import prepare_result_background,inherit_background
        with logger.contextualize(job_id='background-'+network_id):
            async with self.session_factory() as session:
                row=await session.get(NetworkRecord,network_id)
                checkpoint=json.loads(row.metadata_json).get('_background',{}) if row else {}
            parent_id=checkpoint.get('parent_network_id')
            if parent_id:
                # Wait outside the background semaphore; restart may schedule a
                # child before its parent. Shield keeps child cancellation local.
                self._schedule_background(parent_id)
                parent_task=self._background_tasks.get(parent_id)
                if parent_task:
                    try:await asyncio.shield(parent_task)
                    except Exception:logger.warning('Parent background unavailable; trying independent preparation network={}',network_id)
            async with self._background_semaphore:
                async with self._lock:
                    async with self.session_factory() as session:
                        row=await session.get(NetworkRecord,network_id)
                        if row is None or row.status!='SUCCESS':return
                        metadata=json.loads(row.metadata_json);checkpoint=metadata.get('_background',{})
                        if checkpoint.get('status')!='pending':return
                        directory=self.output_store.resolve(row.owner_id,row.id,row.output_dir,metadata.get('_output_binding'))
                        artifacts={k:(directory/v).resolve() for k,v in json.loads(row.artifacts_json).items()}
                        if any(not p.is_relative_to(directory) or not p.is_file() for p in artifacts.values()):
                            raise ValueError('Background source artifact is unavailable')
                        source_hash=hashlib.sha256(artifacts['network'].read_bytes()).hexdigest()
                        metadata={**metadata,**checkpoint}
                        parent_artifacts=None
                        if parent_id:
                            parent=await session.get(NetworkRecord,parent_id)
                            if parent is None or parent.owner_id!=row.owner_id or parent.status!='SUCCESS':
                                raise ValueError('Background parent is unavailable')
                            parent_meta=json.loads(parent.metadata_json)
                            parent_directory=self.output_store.resolve(parent.owner_id,parent.id,parent.output_dir,parent_meta.get('_output_binding'))
                            parent_artifacts={k:(parent_directory/v).resolve() for k,v in json.loads(parent.artifacts_json).items()}
                            if any(not p.is_relative_to(parent_directory) or not p.is_file() for p in parent_artifacts.values()):
                                raise ValueError('Background parent artifact is unavailable')
                            expected=json.loads(row.parameters_json).get('source_sha256')
                            if expected and hashlib.sha256(parent_artifacts['network'].read_bytes()).hexdigest()!=expected:
                                raise ValueError('Background parent version changed')
                            metadata.update(bbox=parent_meta.get('bbox'),download_source=parent_meta.get('download_source'))
                # Conversion writes to a private temporary folder; publication is guarded
                # by source SHA and SQL status after all HTTP/native work has completed.
                with tempfile.TemporaryDirectory(prefix='sumo-background-publish-') as temporary:
                    inherited=None
                    if parent_artifacts and parent_artifacts.get('poly'):
                        inherited,diagnostic=await inherit_background(parent_artifacts['network'],parent_artifacts['poly'],artifacts['network'],
                            Path(temporary)/('edited_network_'+metadata['run_stamp']+'.poly.xml'),
                            getattr(self.skill_runtime,'sumo_home',''),crop=checkpoint.get('crop',False))
                    if inherited:
                        enriched=SkillResult({**artifacts,'poly':inherited},{**metadata,'background':{**diagnostic,'source_network_id':parent_id}})
                    else:
                        if parent_artifacts and parent_artifacts.get('osm'):artifacts['osm']=parent_artifacts['osm']
                        enriched=await prepare_result_background(SkillResult(artifacts,metadata),self.skill_runtime,output_directory=Path(temporary))
                    async with self._lock:
                        async with self.session_factory() as session:
                            row=await session.get(NetworkRecord,network_id)
                            if row is None or row.status!='SUCCESS' or hashlib.sha256(artifacts['network'].read_bytes()).hexdigest()!=source_hash:
                                logger.warning('Background result discarded: source changed or deleted network={}',network_id)
                                return
                            current=json.loads(row.metadata_json);files=json.loads(row.artifacts_json)
                            manifest_name=current.get('_output_binding',{}).get('manifest_name','manifest.json')
                            manifest=json.loads((directory/manifest_name).read_text(encoding='utf-8'))
                            layer=enriched.artifacts.get('poly')
                            if layer:
                                destination=directory/layer.name
                                _publish_layer(layer,destination)
                                files['poly']=destination.name
                            diagnostic={**enriched.metadata['background'],'source_sha256':source_hash}
                            current['_background']=diagnostic
                            if metadata.get('bbox') is not None:current['bbox']=metadata['bbox']
                            manifest.update(background=diagnostic,artifacts={**manifest.get('artifacts',{}),**({'poly':files['poly']} if 'poly' in files else {})})
                            write_manifest(directory,manifest,manifest_name)
                            row.artifacts_json=json.dumps(files);row.metadata_json=json.dumps(current)
                            await session.commit()
                            logger.info('Background finished network={} status={} road_status=SUCCESS',network_id,diagnostic['status'])

    async def _run(self, job_id):
        async with self.session_factory() as session:
            job=await session.get(JobRecord,job_id)
            parameters=json.loads(job.parameters_json) if job else {}
        with logger.contextualize(job_id=job_id,session_id=parameters.get('session_id','-')):
            logger.info('路网或车流任务开始 network_type={}',parameters.get('network_type','real'))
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
                        if network_type=='traffic':
                            from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
                            skill_name=TRAFFIC_SKILLS[parameters['method']]
                        else:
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
                    source = await self.artifact(stored_metadata['user_id'], parent_id, 'network')
                    if source is None:
                        raise ValueError('Source network is unavailable')
                    parameters['source_file'] = str(source)
                    catalog = await self.source_catalog(stored_metadata['user_id'],parent_id)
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
                if network_type=='traffic':
                    if not await self.get_network(stored_metadata['user_id'],parent_id,session_id=session_id):
                        raise ValueError('车流源路网不属于当前会话')
                    source=await self.artifact(stored_metadata['user_id'],parent_id,'network')
                    if source is None:raise ValueError('车流源路网不可用')
                    parameters['source_file']=str(source)
                    parameters['input_files']=await self.traffic_input_files(stored_metadata['user_id'],parameters.get('inputs',{}),session_id)
                result = await self.skill_runtime.invoke(skill_name, parameters,
                    directory, cancel_event=self._events[job_id], progress=progress, **options)
                if self._events[job_id].is_set():
                    raise asyncio.CancelledError()
                if network_type=='edited':
                    from backend.skill_runtime.models import SkillResult
                    real_source = await self.has_real_network_source(stored_metadata['user_id'], parent_id)
                    background_supported = real_source and catalog._inverse is not None
                    result=SkillResult(result.artifacts,{**result.metadata,'background_supported':background_supported})
                    if background_supported:
                        result=SkillResult(result.artifacts,{**result.metadata,'background':{
                            'status':'pending','parent_network_id':parent_id,'crop':parameters.get('operation')=='crop'}})
                validated = (getattr(result, "validated", False) is True
                             or result.metadata.get("validated") is True)
                if not validated:
                    raise ValueError("Skill output was not validated")
                artifacts = {}
                required_kinds=('routes','metadata','log') if network_type=='traffic' else ('network','osm','metadata','log','poly')
                for kind in required_kinds:
                    raw = result.artifacts.get(kind)
                    if raw is None:
                        if kind in {"log","poly"} or (kind == 'osm' and network_type in {'simplified','edited'}):
                            continue
                        raise ValueError(f"Required artifact is missing: {kind}")
                    path = Path(raw)
                    path = (directory / path).resolve() if not path.is_absolute() else path.resolve()
                    if (not path.is_relative_to(directory) or not path.is_file()
                            or (kind != "log" and path.stat().st_size == 0)):
                        raise ValueError(f"Invalid or missing artifact: {kind}")
                    artifacts[kind] = path.relative_to(directory).as_posix()
                background=result.metadata.get('background',{})
                progress='completed'
                if network_type=='real' and background.get('status')=='failed':progress='completed_background_unavailable'
                if network_type=='traffic' and result.metadata.get('vehicle_count')==0:progress='completed_empty_demand'
                elif network_type=='traffic' and result.metadata.get('validation',{}).get('target_met') is False:
                    progress='completed_target_unmet'
                await self._finish(job_id, "SUCCESS", progress, result=(artifacts, {**result.metadata, 'network_type': network_type}))
                if result.metadata.get('background',{}).get('status')=='pending' and 'poly' not in artifacts:
                    self._schedule_background(job.network_id)
        except asyncio.CancelledError:
            await self._finish(job_id, "CANCELED", "canceled")
            raise
        except Exception as exc:
            logger.exception('路网或车流任务失败 job={} 原因={}', job_id,str(exc))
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
                user_id = json.loads(network.metadata_json).get('user_id')
                if result:
                    artifacts, metadata = result
                    network.artifacts_json = json.dumps(artifacts)
                    old_metadata = json.loads(network.metadata_json)
                    checkpoint=({'_background':{**metadata['background'],'bbox':metadata.get('bbox'),'run_stamp':metadata.get('run_stamp')}}
                        if metadata.get('background',{}).get('status')=='pending' and 'poly' not in artifacts else {})
                    network.metadata_json = json.dumps({**public_metadata(metadata),**checkpoint,
                        **({'_output_binding': old_metadata['_output_binding']} if old_metadata.get('_output_binding') else {})}, allow_nan=False)
                job.status, job.progress, job.error = status, progress, error
                job.updated_at = job.finished_at = now
                network.status, network.updated_at = status, now
                try:
                    self._write_job_manifest(job, network, user_id)
                except (OSError, ValueError, TypeError):
                    if status == 'SUCCESS':
                        raise  # A required manifest must finalize before publishing success.
                    logger.exception('Unable to update manifest for job {}', job_id)
                await session.commit()
                logger.info('路网或车流任务{} id={} status={} stage={} 原因={}',
                    '完成' if status=='SUCCESS' else '失败' if status=='FAILED' else '已取消',job_id,status,progress,error or '-')

    def _write_job_manifest(self, job, network, user_id=None):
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
        user_id = user_id if user_id is not None else json.loads(network.metadata_json).get('user_id')
        if user_id is not None:
            manifest['user_id'] = user_id
        write_manifest(directory, manifest, filename)
