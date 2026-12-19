"""Demand jobs and input assets share owner/session and durable queue contracts."""
import asyncio
from fastapi import APIRouter,Depends,HTTPException,Query
from backend.infrastructure.logging import logger
from fastapi.responses import FileResponse
from pydantic import Field
from backend.api.dependencies import get_job_manager
from backend.api.identity import validated_owner
from backend.simulation.resources import JobConflictError
from backend.skill_runtime.traffic_models import TrafficRequest

router=APIRouter(prefix='/api',tags=['traffic'])

class TrafficSubmission(TrafficRequest):
    request_id:str=Field(min_length=1,max_length=128)

@router.post('/traffic')
async def submit_traffic(request:TrafficSubmission,user_id:str=Depends(validated_owner),
        session_id:str=Query(min_length=1,max_length=80),manager=Depends(get_job_manager)):
    try:return await manager.submit_traffic(user_id,request.model_dump(exclude={'request_id'},exclude_none=True),request.request_id,session_id)
    except JobConflictError as exc:raise HTTPException(409,str(exc)) from exc
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc

@router.get('/traffic')
async def list_traffic(user_id:str=Depends(validated_owner),session_id:str=Query(min_length=1,max_length=80),manager=Depends(get_job_manager)):
    return {'traffic':await manager.list_traffic(user_id,session_id)}

@router.get('/traffic-inputs')
async def list_inputs(user_id:str=Depends(validated_owner),session_id:str=Query(min_length=1,max_length=80),manager=Depends(get_job_manager)):
    store=getattr(manager,'upload_store',None)
    if not store:
        return {'inputs': [], 'regions': []}
    inputs = await asyncio.to_thread(store.list_inputs, user_id, session_id)
    regions = await asyncio.to_thread(store.list_regions, user_id, session_id)
    return {'inputs': inputs, 'regions': regions}

@router.get('/traffic-inputs/{input_id}/file')
async def get_input_file(input_id:str,region:bool=False,user_id:str=Depends(validated_owner),session_id:str=Query(min_length=1,max_length=80),manager=Depends(get_job_manager)):
    try:
        store = manager.upload_store
        descriptor = await asyncio.to_thread(store.get_region if region else store.get_input,
                                             user_id, input_id, session_id)
        path = await asyncio.to_thread(store.region_path if region else store.input_path,
                                       user_id, input_id, session_id)
    except (ValueError,AttributeError) as exc:raise HTTPException(404,'找不到此会话中的输入文件') from exc
    logger.bind(session_id=session_id).info('[文件下载] 已核验当前会话的输入文件，开始发送。')
    return FileResponse(path,filename=descriptor['name'],media_type='application/octet-stream')
