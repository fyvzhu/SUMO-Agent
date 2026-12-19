"""Persistent resource views. user_id is ownership isolation, not authentication."""
import hashlib
import json
import math
import re
from pathlib import Path, PureWindowsPath

from sqlalchemy import select, func

from backend.infrastructure.artifacts import file_sha256
from backend.model.network_record import NetworkRecord
from backend.model.job_record import JobRecord

ZONE_ARTIFACTS = ('taz', 'zones_geojson', 'zones_shp', 'zone_ids')
ARTIFACT_KINDS = frozenset({"network", "osm", "poly", "metadata", "log", "routes", *ZONE_ARTIFACTS})


class JobConflictError(ValueError):
    pass


class ArtifactUnavailableError(JobConflictError):
    pass


def owner_key(owner_id: str) -> str:
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 512:
        raise ValueError("user_id must be a non-empty string of at most 512 characters")
    return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def safe_text(value, root: Path, limit: int | None = 2000) -> str:
    text = str(value).replace(str(root), "[workspace]")
    text = text.replace(root.as_posix(), "[workspace]")
    text = re.sub(r"[A-Za-z]:[\\/][^\s\"'<>]+", "[path]", text)
    text = re.sub(r"(?<![\w:])/(?:[^\s/\"'<>]+/)*[^\s\"'<>]+", "[path]", text)
    return text[:limit]


def job_view(row, directory=None, quality=None, edit_result=None) -> dict:
    chart = None
    from backend.infrastructure.sumo.errors import failure_message
    notification = {
        'SUCCESS': '路网已生成，已通过必要校验。',
        'FAILED': failure_message(row.error),
        'CANCELED': '路网生成任务已取消。',
    }.get(row.status)
    parameters=json.loads(row.parameters_json)
    if row.status=='SUCCESS' and row.progress=='completed_background_unavailable':
        notification='路网已生成并通过必要校验，但背景文件转换失败。道路文件仍可下载，具体原因已记录在生成日志中。'
    if parameters.get('network_type')=='traffic':
        notification={'SUCCESS':'车流已生成并通过必要校验。',
            'FAILED':'车流生成失败，未加入仿真资源。详细原因已记录在后端日志中。','CANCELED':'车流生成任务已取消。'}.get(row.status)
        if parameters.get('method') == 'detector' and row.status == 'FAILED':
            missing = re.fullmatch(r'ValueError: 候选路线池未覆盖 (\d+) 条正流量道路（([\w.#、+\-]{1,250})），请补充候选路线。', row.error or '')
            if missing:
                notification = (f'车流生成失败，候选路线未经过 {missing[1]} 条有流量的道路'
                                f'（例如 {missing[2]}）。请核对道路编号，或提供覆盖这些道路的候选路线文件（.rou.xml）。')
            elif (row.error or '').startswith('ValueError: 候选路线池未覆盖'):
                notification = '车流生成失败，候选路线未覆盖所有有流量的道路。请核对道路编号，或提供覆盖这些道路的候选路线文件（.rou.xml）。'
        if row.status=='SUCCESS' and row.progress=='completed_empty_demand':
            notification='本次有效需求为0辆，已保存并通过加载校验。可在右侧查看，或调整车流程度、数量及生成时长。'
        if row.status=='SUCCESS' and row.progress=='completed_target_unmet':
            notification='车流已生成，但实测未达到请求的负载等级。实际进入量、速度、排队和完成量可在右侧车流资源中查看。'
        if parameters.get('method') == 'edit':
            notification = {'SUCCESS':'车流已修改并通过必要校验，原文件已保留。',
                            'FAILED':'车流修改失败，未发布新版本。请核对源文件与修改要求。',
                            'CANCELED':'车流修改任务已取消。'}.get(row.status)
            if row.status == 'SUCCESS' and edit_result:
                notification += '\n' + edit_result['text']
                if 'before_mix' in edit_result and 'after_mix' in edit_result:
                    chart = {'kind':'mix','title':'计划车型构成对比','before_mix':edit_result['before_mix'],
                             'after_mix':edit_result['after_mix']}
    if parameters.get('network_type') == 'edited':
        if row.status == 'SUCCESS':
            notification = '路网已修改并通过必要校验，原始路网文件已保留。'
        elif row.status == 'CANCELED':
            notification = '路网修改任务已取消。'
    if row.status == 'SUCCESS' and parameters.get('network_type') != 'traffic':
        if quality == 'advisory':
            notification += '部分道路或抽样路径通行受限，使用前请核对所需路线。'
        elif quality == 'review_required':
            notification += '路网连通性或路径探测需复核，详情见校验报告。'
    if row.status == 'SUCCESS' and directory:
        notification += f'\n保存位置：{directory}\n您可以在右侧仿真资源栏查看和下载相关文件。'
    return {
        "id": row.id, "job_id": row.id, "network_id": row.network_id,
        "request_id": row.request_id, "status": row.status, "progress": row.progress,
        "parameters": json.loads(row.parameters_json), "error": row.error,
        'session_id':json.loads(row.parameters_json).get('session_id'),
        'notification': notification,
        **({'chart':chart} if chart else {}),
        **{key: getattr(row, key).isoformat() if getattr(row, key) else None
           for key in ("created_at", "updated_at", "started_at", "finished_at")},
    }


def public_metadata(raw: dict) -> dict:
    if not isinstance(raw, dict):
        return {}

    def numeric(value):
        if isinstance(value, bool) or value is None:
            return True
        if isinstance(value, (int, float)):
            return not isinstance(value, float) or math.isfinite(value)
        if isinstance(value, list):
            return all(numeric(child) for child in value)
        if isinstance(value, dict):
            return all(key in {"west", "south", "east", "north", "min_lon", "min_lat",
                               "max_lon", "max_lat", "minlon", "minlat", "maxlon", "maxlat"}
                       and numeric(child) for key, child in value.items())
        return False
    allowed = ("nodes", "edges", "tls_count", "bbox", "validated", "background_supported", "vehicle_count", "begin", "end")
    result = {key: value for key, value in raw.items() if key in allowed and numeric(value)}
    zones = raw.get('admin_zones')
    if isinstance(zones, dict) and zones.get('status') in ('ready', 'unavailable', 'failed'):
        info = {'status': zones['status']}
        for field in ('zone_count', 'scope_edges', 'mapped_edges', 'admin_level'):
            if type(zones.get(field)) is int:
                info[field] = zones[field]
        if re.fullmatch('[0-9a-f]{64}', str(zones.get('taz_sha256'))):
            info['taz_sha256'] = zones['taz_sha256']
        result['admin_zones'] = info
    if raw.get('network_type')=='traffic' or raw.get('method') in {'edit','random','od_pair','geo_od','taz_od','turn_ratio','detector','gps'}:
        result.update({k:raw[k] for k in ('method','arrival_process','source_sha256','demand_sha256') if isinstance(raw.get(k),str)})
        result['resource_type']='demand'
        if raw.get('method') == 'edit':
            result.update({k:raw[k] for k in ('operation','source_demand_id','source_demand_sha256')
                           if isinstance(raw.get(k),str)})
            edit = raw.get('edit_result') or {}
            if isinstance(edit.get('text'), str):
                summary = {'text':safe_text(edit['text'],Path.cwd())}
                for key in ('before_mix','after_mix'):
                    if isinstance(edit.get(key), dict):
                        summary[key] = {k:v for k,v in edit[key].items() if isinstance(v,int)}
                result['edit_result'] = summary
        # Persisting and returning a public record use this same projection.
        # Keep the canonical public fields stable through both passes.
        report={}
        for field in ('traffic_validation','validation'):
            if isinstance(raw.get(field),dict):report.update(raw[field])
        for field in ('target_level','achieved_level','target_met','rate_vph','load_metrics'):
            if field in raw:report[field]=raw[field]
        fields={'expected_exact_count','expected_vehicles','requested_departures','boundary_only','sumo_load','strict_routing',
            'simulation_executed','fit_scope','observations','engine','input_vehicles','input_records','candidate_routes',
            'mapping_count','scale','matrix_vehicles','zones','fill_gaps_m','accuracy','routing_status'}
        result['traffic_validation']={k:v for k,v in report.items() if k in fields and (isinstance(v,(str,bool,int,float)) or v is None)}
        for key in ('target_level','achieved_level'):
            if report.get(key) in {'light','medium','heavy','unobserved'}:
                result[key]=report[key]
        if isinstance(report.get('target_met'),bool):result['target_met']=report['target_met']
        if isinstance(report.get('rate_vph'),(int,float)) and math.isfinite(report['rate_vph']):
            result['rate_vph']=report['rate_vph']
        metrics=report.get('load_metrics',{})
        metric_fields={'planned','inserted','completed','running','waiting_to_depart','not_released',
            'mean_speed_mps','mean_accumulation','production_vkm_h','speed_ratio','speed_limit_ratio','halting_fraction','mean_queue_m',
            'max_queue_m','mean_depart_delay_s','mean_pending_depart_delay_s','mean_time_loss_s','throughput_vph'}
        result['load_metrics']={k:v for k,v in metrics.items() if k in metric_fields
            and isinstance(v,(int,float)) and math.isfinite(v)}
    # Background diagnostics remain in internal manifests/logs, never public UI metadata.
    if raw.get('download_source') in {'osm_map', 'overpass'}:
        result['download_source'] = raw['download_source']
    if raw.get('quality_status') in {'pass', 'advisory', 'review_required', 'fail'}:
        result['quality_status'] = raw['quality_status']
    if raw.get('network_type') in {'real', 'simplified', 'edited'}:
        result['network_type'] = raw['network_type']
    elif raw.get('skill') == 'simplified-network-generation-skill':
        result['network_type'] = 'simplified'
    report = raw.get('validation')
    if isinstance(report, dict):
        statuses = {'pass','advisory','review_required','fail','not_applicable'}
        fields = {'tested','submitted','routed','failed','unresolved','seed','strict','batch_completed',
                  'nodes','edges','tls_count','weak_components','strong_components','largest_weak_fraction',
                  'largest_strong_fraction','usable_edges','entries','exits','interior','unexpected_count',
                  'off_corridor','core_components','boundary_pairs','boundary_reachable','invalid_endpoint',
                  'unreachable','timeout_count','tool_error','compared','exhaustive','before','after','lost',
                  'unexpected_lost','unexpected_removed','unexpected_turns'}
        text_fields = {'log','error','reason','count_semantics'}
        def project(value):
            if not isinstance(value, dict):
                return {}
            safe = {}
            for key, item in value.items():
                if key == 'status' and isinstance(item, str) and item in statuses:
                    safe[key] = item
                elif key in text_fields and isinstance(item, str):
                    safe[key] = safe_text(item, Path.cwd(), limit=16000)
                elif key in fields and (item is None or isinstance(item, (bool,int,float))) and numeric(item):
                    safe[key] = item
                elif key in {'comparison','statistics','classes','structure','permissions','connectivity','sumo_load','routeability','usable_edges'} and isinstance(item, dict):
                    if key in {'classes','usable_edges'}:
                        safe[key] = {kind:(project(values) if isinstance(values,dict) else values)
                                     for kind,values in item.items() if kind in {'passenger','bus','truck','bicycle','pedestrian'}
                                     and (isinstance(values,dict) or numeric(values))}
                    else:
                        safe[key] = project(item)
            return safe
        result['validation'] = project(report)
    # Keep data attribution in downloadable metadata without publishing CLI or local paths.
    if raw.get('network_type') not in {'simplified','uploaded'}:
        result.update({"osm_attribution": "© OpenStreetMap contributors", "osm_license": "ODbL 1.0",
                       "osm_copyright_url": "https://www.openstreetmap.org/copyright"})
    if raw.get('network_type') == 'uploaded':
        result.update(network_type='uploaded',source_sha256=raw.get('source_sha256'))
    return result


def network_view(row, finished_at=None) -> dict:
    kinds = json.loads(row.artifacts_json)
    parameters = json.loads(row.parameters_json)
    raw_filename = kinds.get('network') or kinds.get('routes')
    filename = (PureWindowsPath(raw_filename).name if isinstance(raw_filename,str)
                and not PureWindowsPath(raw_filename).is_absolute()
                and not Path(raw_filename).is_absolute() else None)
    return {
        "id": row.id, "network_id": row.id, "job_id": row.job_id,
        'type':'demand' if parameters.get('network_type')=='traffic' else 'network',
        'filename':filename, 'name':filename or parameters.get('network_name') or row.id,
        "status": row.status, "parameters": parameters,
        'session_id':parameters.get('session_id'),
        "metadata": public_metadata(json.loads(row.metadata_json)),
        "artifacts": sorted(key for key in kinds if key in ARTIFACT_KINDS),
        "resource_at": (finished_at or row.created_at).isoformat() + "Z",
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
    }


def _published_resources(owner_id):
    # Imported files have no job. Background updates must not reorder the cards.
    return (select(NetworkRecord, JobRecord.finished_at)
            .outerjoin(JobRecord, (JobRecord.id == NetworkRecord.job_id)
                       & (JobRecord.owner_id == NetworkRecord.owner_id))
            .where(NetworkRecord.owner_id == owner_key(owner_id), NetworkRecord.status == "SUCCESS"))


class ResourceAccess:
    async def list_networks(self, owner_id: str, session_id=None, resource_type='network') -> list:
        query = _published_resources(owner_id).order_by(
            func.coalesce(JobRecord.finished_at, NetworkRecord.created_at).desc(),
            NetworkRecord.created_at.desc(), NetworkRecord.id.desc())
        async with self.session_factory() as session:
            result = []
            for row, finished_at in await session.execute(query):
                params = json.loads(row.parameters_json)
                if session_id is not None and params.get('session_id') != session_id:
                    continue
                if (params.get('network_type') == 'traffic') == (resource_type == 'traffic'):
                    result.append(network_view(row, finished_at))
            return result

    async def get_network(self, owner_id: str, network_id: str, session_id=None) -> dict | None:
        query = _published_resources(owner_id).where(NetworkRecord.id == network_id)
        async with self.session_factory() as session:
            record = (await session.execute(query)).one_or_none()
            if not record:
                return None
            row, finished_at = record
            if session_id is not None and json.loads(row.parameters_json).get('session_id') != session_id:
                return None
            return network_view(row, finished_at)

    async def artifact(self, owner_id: str, network_id: str, kind: str, session_id=None) -> Path | None:
        key = owner_key(owner_id)
        if kind not in ARTIFACT_KINDS:
            return None
        async with self.session_factory() as session:
            row = await session.scalar(select(NetworkRecord).where(
                NetworkRecord.id == network_id, NetworkRecord.owner_id == key,
            ))
            if row is None or (session_id is not None and json.loads(row.parameters_json).get('session_id')!=session_id):
                return None
            if row.status != "SUCCESS":
                raise ArtifactUnavailableError("Network artifacts are not ready")
            relative = json.loads(row.artifacts_json).get(kind)
            if not isinstance(relative, str) or not relative:
                return None
            windows_path = PureWindowsPath(relative)
            if (Path(relative).is_absolute() or windows_path.drive or windows_path.root
                    or ".." in Path(relative).parts or ".." in windows_path.parts):
                return None
            try:
                meta = json.loads(row.metadata_json)
                uploaded = json.loads(row.parameters_json).get('network_type') == 'uploaded'
                if uploaded and Path(row.output_dir) == self.upload_store.root / key / row.id:
                    directory = Path(row.output_dir)
                    if directory.resolve() != directory:
                        return None
                else:
                    directory = self.output_store.resolve(key, row.id, row.output_dir, meta.get('_output_binding'))
                if meta.get('_internal_manifest') and kind in ('metadata','log'):
                    directory = self.output_store.manifest_directory(key, row.id)
                path = (directory / relative).resolve()
                if not path.is_relative_to(directory) or not path.is_file():
                    return None
            except (OSError, ValueError, RuntimeError):
                return None
            params = json.loads(row.parameters_json)
            if params.get('network_type') == 'uploaded' and kind == 'network':
                import asyncio
                expected = json.loads(row.metadata_json)['source_sha256']
                if await asyncio.to_thread(file_sha256, path) != expected:
                    raise ValueError('上传的路网内容已变化，请重新上传。')
            return path
