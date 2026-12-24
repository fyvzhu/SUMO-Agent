"""Local actions only accept a published experiment and its recorded choices."""
import asyncio
import os
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.api.dependencies import get_job_manager
from backend.api.identity import validated_owner
from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.signals.experiment import launch
from backend.infrastructure.logging import logger
from .netedit import local

router = APIRouter(prefix='/experiments',dependencies=[Depends(local)])


class Action(BaseModel):
    action: Literal['play','folder']
    strategy: str | None = None
    mode: Literal['standard','real_world'] = 'standard'


@router.post('/{resource_id}')
async def open_experiment(resource_id: str, body: Action, session_id: str = Query(min_length=1),
                          user_id: str = Depends(validated_owner), manager=Depends(get_job_manager)):
    row = await manager.get_network(user_id,resource_id,session_id=session_id)
    if not row or row['type']!='experiment' or row['status']!='SUCCESS':
        raise HTTPException(404,'未找到本会话的实验')
    info = row['metadata']
    async def checked(kind):
        path = await manager.artifact(user_id,resource_id,kind,session_id=session_id)
        if not path or await asyncio.to_thread(file_sha256,path)!=info['hashes'][kind]:
            raise HTTPException(409,'实验文件缺失或已被修改')
        return path
    if body.action=='folder':
        os.startfile((await checked('report_pdf')).parent)
    else:
        if body.strategy not in info['experiment']['strategies']:
            raise HTTPException(422,'请选择本次实验运行过的策略')
        for kind in ('network','routes','poly','stops','tls_'+body.strategy,'standard'):
            if kind in info['hashes']:
                await checked(kind)
        launch(find_binary('sumo-gui',manager.skill_runtime.sumo_home),
               await checked('cfg_'+body.strategy),await checked(body.mode))
    logger.bind(session_id=session_id).info('[实验结果] {} {} {}',resource_id,body.action,body.strategy)
    return {'ok':True}
