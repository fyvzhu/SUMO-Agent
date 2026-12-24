import asyncio
import time
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update

from backend.persistence.models.job_record import JobRecord
from backend.persistence.models.network_record import NetworkRecord
from backend.simulation.resources import public_metadata, safe_text
from backend.infrastructure.artifacts import file_sha256, write_manifest
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import job_label
from backend.skill_runtime.registry import default_registry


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
                            logger.exception('[清单恢复] 无法恢复已取消任务的清单，任务 {}', job.id)
                    continue
                job.status, job.progress, job.error = status, progress, error
                job.updated_at = job.finished_at = now
                if network is not None:
                    network.status, network.updated_at = status, now
                    try:
                        self._write_job_manifest(job, network)
                    except (OSError, ValueError, TypeError):
                        logger.exception('[清单恢复] 无法核对中断任务的清单，任务 {}', job.id)
            await session.execute(update(NetworkRecord).where(NetworkRecord.status.in_(("PENDING", "RUNNING")))
                .values(status=status, updated_at=now))
            await session.commit()

    def _task_done(self, job_id, task):
        self._evaluations.pop(job_id, None)
        self._tasks.pop(job_id, None)
        self._events.pop(job_id, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error("[状态保存] 后台任务 {} 的最终状态保存失败，异常类型 {}",
                         job_id, type(task.exception()).__name__)

    def _schedule_background(self,network_id):
        if self._closing or network_id in self._background_tasks:return
        task=asyncio.create_task(self._prepare_background(network_id),name='background-'+network_id)
        self._background_tasks[network_id]=task
        def done(completed):
            self._background_tasks.pop(network_id,None)
            if not completed.cancelled() and completed.exception():
                logger.opt(exception=completed.exception()).error('[背景异常] 后台处理失败，已发布道路不受影响，路网 {}',network_id)
        task.add_done_callback(done)

    async def _prepare_background(self,network_id):
        """Background work never occupies the road worker or changes road/job status."""
        import tempfile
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
                    except Exception:logger.warning('[背景准备] 未能继承源路网背景，尝试独立准备，路网 {}',network_id)
            async with self._background_semaphore:
                async with self._lock:
                    async with self.session_factory() as session:
                        row=await session.get(NetworkRecord,network_id)
                        if row is None or row.status!='SUCCESS':return
                        metadata=json.loads(row.metadata_json);checkpoint=metadata.get('_background',{})
                        if checkpoint.get('status')!='pending':return
                        directory=self.output_store.resolve(row.owner_id,row.id,row.output_dir,metadata.get('_output_binding'))
                        artifacts={k:(directory/v).resolve() for k,v in json.loads(row.artifacts_json).items()
                                   if k not in ('metadata','log')}
                        if any(not p.is_relative_to(directory) or not p.is_file() for p in artifacts.values()):
                            raise ValueError('Background source artifact is unavailable')
                        source_hash = await asyncio.to_thread(file_sha256, artifacts['network'])
                        metadata={**metadata,**checkpoint}
                        parent_artifacts=None
                        if parent_id:
                            parent=await session.get(NetworkRecord,parent_id)
                            if parent is None or parent.owner_id!=row.owner_id or parent.status!='SUCCESS':
                                raise ValueError('Background parent is unavailable')
                            parent_meta=json.loads(parent.metadata_json)
                            parent_directory=self.output_store.resolve(parent.owner_id,parent.id,parent.output_dir,parent_meta.get('_output_binding'))
                            parent_artifacts={k:(parent_directory/v).resolve() for k,v in json.loads(parent.artifacts_json).items() if k not in ('metadata','log')}
                            if any(not p.is_relative_to(parent_directory) or not p.is_file() for p in parent_artifacts.values()):
                                raise ValueError('Background parent artifact is unavailable')
                            expected=json.loads(row.parameters_json).get('source_sha256')
                            if expected and await asyncio.to_thread(file_sha256, parent_artifacts['network']) != expected:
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
                            if row is None or row.status!='SUCCESS' or await asyncio.to_thread(file_sha256, artifacts['network']) != source_hash:
                                logger.warning('[背景处理] 源路网已变更或删除，放弃本次背景结果，路网 {}',network_id)
                                return
                            current=json.loads(row.metadata_json);files=json.loads(row.artifacts_json)
                            manifest_name=current.get('_output_binding',{}).get('manifest_name','manifest.json')
                            manifest_dir = self.output_store.manifest_directory(row.owner_id,row.id) if current.get('_internal_manifest') else directory
                            manifest=json.loads((manifest_dir/manifest_name).read_text(encoding='utf-8'))
                            layer=enriched.artifacts.get('poly')
                            if layer:
                                destination=directory/layer.name
                                _publish_layer(layer,destination)
                                files['poly']=destination.name
                            diagnostic={**enriched.metadata['background'],'source_sha256':source_hash}
                            current['_background']=diagnostic
                            if metadata.get('bbox') is not None:current['bbox']=metadata['bbox']
                            manifest.update(background=diagnostic,artifacts={**manifest.get('artifacts',{}),**({'poly':files['poly']} if 'poly' in files else {})})
                            write_manifest(manifest_dir,manifest,manifest_name)
                            row.artifacts_json=json.dumps(files);row.metadata_json=json.dumps(current)
                            await session.commit()
                            emit = logger.warning if diagnostic['status'] in ('failed','empty') else logger.success
                            emit('[背景处理] 背景处理结束，状态 {}，已发布的道路不受影响。', diagnostic['status'])

    async def _run(self, job_id):
        async with self.session_factory() as session:
            job=await session.get(JobRecord,job_id)
            parameters=json.loads(job.parameters_json) if job else {}
        with logger.contextualize(job_id=job_id,session_id=parameters.get('session_id','-')):
            await self._execute(job_id)

    async def _execute(self, job_id):
        stage = '任务准备'
        label = '后台任务'
        started = time.monotonic()
        last_step = ''
        try:
            async with self._semaphore:
                started = time.monotonic()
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
                        label = job_label(parameters)
                        network_type = parameters.pop('network_type', 'real')
                        session_id=parameters.pop('session_id',None)
                        parameters.pop('output_dir', None)
                        skill_name = default_registry().for_job(network_type, parameters.get('method')).name
                        parent_id = parameters.pop('parent_network_id', None)
                        job.status, job.progress = "RUNNING", "preparing"
                        job.started_at = job.updated_at = datetime.utcnow()
                        network.status, network.updated_at = "RUNNING", job.updated_at
                        await session.commit()
                logger.info('[任务执行] 正在执行{}，检查输出位置及本次任务需要的资源。', label)
                stage = '资源核验'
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
                    nonlocal last_step
                    if network_type == 'experiment' and isinstance(stage, dict):
                        self._evaluations[job_id] = stage
                        stage = stage['message']
                    last_step = stage
                    logger.debug('执行进度 {}', stage)
                    async with self._lock:
                        async with self.session_factory() as session:
                            await session.execute(update(JobRecord).where(
                                JobRecord.id == job_id, JobRecord.status == "RUNNING").values(
                                progress=safe_text(stage, self.workspace_root)[:255], updated_at=datetime.utcnow()))
                            await session.commit()
                options = ({'manifest_name': binding['manifest_name'], 'allow_existing_output': True} if binding else {})
                if network_type=='experiment':
                    parameters.update(await self.scenario_files(stored_metadata['user_id'],session_id,parameters))
                elif skill_name=='traffic-edit-skill':
                    parameters.pop('method')
                    parameters.update(await self.demand_files(stored_metadata['user_id'], session_id, parameters))
                elif network_type=='traffic':
                    if not await self.get_network(stored_metadata['user_id'],parent_id,session_id=session_id):
                        raise ValueError('车流源路网不属于当前会话')
                    source=await self.artifact(stored_metadata['user_id'],parent_id,'network')
                    if source is None:raise ValueError('车流源路网不可用')
                    parameters['source_file']=str(source)
                    parameters['input_files']=await self.traffic_input_files(stored_metadata['user_id'],parameters.get('inputs',{}),session_id)
                stage = '技能执行'
                last_step = '输入校验'
                result = await self.skill_runtime.invoke(skill_name, parameters,
                    directory, cancel_event=self._events[job_id], progress=progress, **options)
                stage = '结果核验'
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
                if network_type == 'experiment':
                    required_kinds = tuple(result.artifacts)
                if network_type == 'real':
                    from .resources import ZONE_ARTIFACTS
                    required_kinds += tuple(k for k in ZONE_ARTIFACTS if k in result.artifacts)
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
                audited = {**result.metadata, 'network_type': network_type}
                logger.info('[结果核验] skill={} 产物={} 业务结果={} 背景={} 质量={}',
                            skill_name, sorted(artifacts), progress, background.get('status', '-'),
                            audited.get('quality_status', '-'))
                if self._events[job_id].is_set():
                    raise asyncio.CancelledError()
                stage = '资源登记'
                await self._finish(job_id, "SUCCESS", progress, started=started,
                                   result=(artifacts, audited))
                if result.metadata.get('background',{}).get('status')=='pending' and 'poly' not in artifacts:
                    self._schedule_background(job.network_id)
        except asyncio.CancelledError:
            await self._finish(job_id, "CANCELED", "canceled", started=started)
            raise
        except Exception as exc:
            failure, detail = _failure_detail(exc, last_step if stage == '技能执行' else stage)
            logger.bind(reason_in_message=True).opt(exception=True).error(
                '[任务失败] {}在「{}」阶段中止，原因 {}', label, failure, detail)
            await self._finish(job_id, "FAILED", "failed",
                               error=safe_text(f'{type(exc).__name__}: {exc}', self.workspace_root))

    async def _finish(self, job_id, status, progress, error=None, result=None, *, started=None):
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
                        logger.exception('[任务取消] 无法更新已取消任务的清单，任务 {}', job.id)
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
                    if status == 'SUCCESS' and result:
                        meta = json.loads(network.metadata_json)
                        filename = meta.get('_output_binding',{}).get('manifest_name','manifest.json')
                        if artifacts.get('metadata') == filename and artifacts.get('log',filename) == filename:
                            internal = self.output_store.manifest_directory(job.owner_id,network.id)
                            internal.mkdir(mode=0o700, parents=True,exist_ok=False)
                            src = Path(network.output_dir)/filename
                            write_manifest(internal,json.loads(src.read_text(encoding='utf8')),filename)
                            meta['_internal_manifest'] = True
                            network.metadata_json = json.dumps(meta)
                            src.unlink()
                except (OSError, ValueError, TypeError):
                    if status == 'SUCCESS':
                        raise  # A required manifest must finalize before publishing success.
                    logger.exception('[清单保存] 无法更新任务清单，任务 {}', job_id)
                task_parameters = json.loads(job.parameters_json)
                label = job_label(task_parameters)
                await session.commit()
                # Database timestamps may be rounded to a whole second. Time this execution locally.
                elapsed = time.monotonic() - started if started is not None else None
                log = logger.bind(job_id=job_id, session_id=task_parameters.get('session_id','-'))
                if status == 'SUCCESS' and result:
                    _log_result(log, label, result[1], elapsed)
                elif status == 'CANCELED':
                    log.info('[任务取消] {}已停止，任务状态和取消结果已登记。', label)
                else:
                    log.debug('任务终态 {}，阶段 {}，诊断 {}', status, progress, error)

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


def _failure_detail(exc, fallback):
    stages = {'download':'地图下载', 'conversion':'路网转换', 'validation':'路网校验',
              'repairing_connections':'连接修复', 'extracting_connected_core':'连通核心提取',
              'validating_conditioned_network':'路网校验', 'generating':'路网生成'}
    stage = getattr(exc, 'log_stage', None) or getattr(exc.__cause__, 'log_stage', None)
    stage = stage or stages.get(getattr(exc, 'stage', None)) or stages.get(fallback, fallback)
    report = getattr(exc, 'report', None) or getattr(exc.__cause__, 'report', None)
    if isinstance(report, dict):
        for key, name in [('structure','结构与权限检查'), ('sumo_load','SUMO 加载检查')]:
            check = report.get(key, {})
            if check.get('status') == 'fail':
                return name, check.get('error') or str(exc)
    detail = str(exc) or type(exc).__name__
    if getattr(exc, 'stage', None):
        detail = detail.removeprefix(f'[{exc.stage}] ')
    return stage.removeprefix('正在'), detail


def _log_result(log, label, metadata, elapsed):
    """Report the committed outcome, keeping diagnostic quality separate from publication."""
    duration = f'，执行耗时 {elapsed:.2f} 秒' if elapsed is not None else ''
    checks = metadata.get('validation') or {}
    background = (metadata.get('background') or {}).get('status')
    issues = []
    if metadata.get('quality_status') == 'review_required' or checks.get('status') == 'review_required':
        names = [title for key, title in [('connectivity', '连通性'), ('routeability', '路径探测')]
                 if checks.get(key, {}).get('status') == 'review_required']
        issues.append(('、'.join(names) or '路网质量') + '待复核')
    elif checks.get('status') == 'advisory':
        routes = checks['routeability']
        log.info('[质量提示] {}存在局部通行限制，抽样可达 {}/{} 组，请按实际起终点核对路线。',
                 label, routes['routed'], routes['submitted'])
    if background in ('failed', 'pending', 'empty'):
        issues.append({'failed':'背景转换失败', 'pending':'背景仍在准备', 'empty':'背景要素为空'}[background])
    if checks.get('target_met') is False:
        issues.append('实测负载未达目标')
    if metadata.get('vehicle_count') == 0:
        issues.append('本次需求为零')
    if issues:
        emit = log.info if background == 'pending' and len(issues) == 1 else log.warning
        emit('[任务完成] {}已保存，{}{}。', label, '，'.join(issues), duration)
    else:
        log.success('[任务完成] {}已通过必要校验，结果已保存并登记{}。', label, duration)
