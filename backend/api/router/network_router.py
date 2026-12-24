"""Local prototype: user_id isolates ownership, not authenticated identity."""
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from backend.infrastructure.logging import logger
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse,Response
from backend.skill_runtime.visualization_models import VisualizationRequest

from backend.api.dependencies import get_job_manager
from backend.simulation import ArtifactUnavailableError, JobConflictError, NetworkJobManager
from backend.simulation.resources import public_metadata, safe_text
from backend.skill_runtime.query_models import QueryRequest
from backend.api.identity import validated_owner

from .experiments import router as experiment_router

router = APIRouter(prefix="/api", tags=["networks"])
router.include_router(experiment_router)


@router.post('/networks/{network_id}/visualization')
async def visualize_network(network_id:str,request:VisualizationRequest,user_id:str=Depends(validated_owner),
        session_id:str=Query(min_length=1,max_length=80),manager:NetworkJobManager=Depends(get_job_manager)):
    try:return await manager.visualize_network(user_id,network_id,request.model_dump(exclude_none=True),session_id)
    except LookupError as exc:raise HTTPException(404,str(exc)) from exc
    except JobConflictError as exc:raise HTTPException(409,str(exc)) from exc
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc


@router.get('/networks/{network_id}/view-bundle')
async def view_bundle(network_id:str,user_id:str=Depends(validated_owner),style:str=Query(default='simple',pattern='^(simple|context)$'),
        session_id:str=Query(min_length=1,max_length=80),manager:NetworkJobManager=Depends(get_job_manager)):
    try:
        data=await manager.view_bundle(user_id,network_id,style,session_id)
        logger.bind(session_id=session_id).info('[文件下载] 已准备路网查看包，共 {} 字节，开始发送。', len(data))
        return Response(data,media_type='application/zip',headers={'Content-Disposition':f'attachment; filename="network_{style}.zip"'})
    except LookupError as exc:raise HTTPException(404,str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@router.post('/networks/{network_id}/query')
async def query_network(network_id: str, request: QueryRequest,
                        user_id: str = Depends(validated_owner),
                        session_id: str=Query(min_length=1,max_length=80),
                       manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        return await manager.query_network(user_id, network_id, request.model_dump(exclude_none=True),session_id=session_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/networks")
async def list_networks(user_id: str = Depends(validated_owner),
                        session_id: str=Query(min_length=1,max_length=80),
                        manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        return {"networks": await manager.list_networks(user_id,session_id=session_id)}
    except ValueError as exc:
        raise HTTPException(422, "Invalid user_id") from exc


@router.get("/networks/{network_id}")
async def get_network(network_id: str, user_id: str = Depends(validated_owner),
                      session_id: str=Query(min_length=1,max_length=80),
                      manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        result = await manager.get_network(user_id, network_id,session_id=session_id)
    except ValueError as exc:
        raise HTTPException(404, "Network not found") from exc
    if result is None:
        raise HTTPException(404, "Network not found")
    return result


@router.get("/jobs")
async def list_jobs(user_id: str = Depends(validated_owner),
                    session_id: str=Query(min_length=1,max_length=80),
                    manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        return {"jobs": await manager.list_jobs(user_id,session_id=session_id)}
    except ValueError as exc:
        raise HTTPException(422, "Invalid user_id") from exc


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, user_id: str = Depends(validated_owner),
                  session_id: str=Query(min_length=1,max_length=80),
                  manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        result = await manager.get_job(user_id, job_id,session_id=session_id)
    except ValueError as exc:
        raise HTTPException(404, "Job not found") from exc
    if result is None:
        raise HTTPException(404, "Job not found")
    return result


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, user_id: str = Depends(validated_owner),
                     session_id: str=Query(min_length=1,max_length=80),
                       manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        result = await manager.cancel_job(user_id, job_id,session_id=session_id)
    except JobConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, "Job not found") from exc
    if result is None:
        raise HTTPException(404, "Job not found")
    return result


@router.get("/networks/{network_id}/artifacts/{kind}", response_class=FileResponse)
async def get_artifact(network_id: str, kind: str,
                       user_id: str = Depends(validated_owner),
                       session_id: str=Query(min_length=1,max_length=80),
                       manager: NetworkJobManager = Depends(get_job_manager)):
    try:
        path = await manager.artifact(user_id, network_id, kind,session_id=session_id)
    except ArtifactUnavailableError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, "Artifact not found") from exc
    if path is None:
        raise HTTPException(404, "Artifact not found")
    logger.bind(session_id=session_id).info('[文件下载] 已核验资源归属，正在准备 {} 类型的下载响应。', kind)
    if kind in {"metadata", "log"}:
        try:
            content = path.read_text(encoding="utf-8")
            headers = {"Content-Disposition": f'attachment; filename="{kind}.{"json" if kind == "metadata" else "txt"}"'}
            if kind == "metadata":
                return JSONResponse(public_metadata(json.loads(content)), headers=headers)
            if path.name == 'manifest.json' or path.name.startswith('manifest_'):
                content = json.loads(content).get('conversion_log', '')
            return PlainTextResponse(safe_text(content, manager.workspace_root, limit=None), headers=headers)
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "Artifact not found") from exc
    if kind in {'report_pdf','chart'}:
        return FileResponse(path,media_type='application/pdf' if kind=='report_pdf' else 'image/png')
    media = {'report_md': 'text/markdown', 'experiment': 'application/json',
             'by_seed': 'text/csv', 'summary': 'text/csv', 'zones_geojson': 'application/geo+json', 'zones_shp': 'application/zip', 'zone_ids': 'text/csv'}
    return FileResponse(path, filename=path.name, media_type=media.get(kind, 'application/xml'))
