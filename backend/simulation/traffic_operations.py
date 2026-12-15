"""Owner/session/version bound demand submission on the existing durable queue."""
import asyncio
from backend.skill_runtime.traffic_models import TrafficRequest
from backend.simulation.resources import JobConflictError

class TrafficOperations:
    async def traffic_input_files(self,owner,inputs,session_id):
        result={}
        for role,reference in inputs.items():
            if reference.startswith('resource:'):
                if role!='route_pool':raise ValueError('仅候选路线池支持引用已生成车流资源')
                record=await self.get_network(owner,reference[9:],session_id=session_id)
                if not record or record['parameters'].get('network_type')!='traffic':raise ValueError('候选车流资源不属于此会话')
                path=await self.artifact(owner,reference[9:],'routes')
            else:
                id_=reference.removeprefix('upload:')
                store=getattr(self,'upload_store',None)
                if store is None:raise ValueError('车流输入存储不可用')
                descriptor=await asyncio.to_thread(store.get_input,owner,id_,session_id)
                if descriptor['role']!=role:raise ValueError('输入资源角色与所需文件不符：'+role)
                path=await asyncio.to_thread(store.input_path,owner,id_,session_id)
            if path is None:raise ValueError('车流输入文件不可用')
            result[role]=str(path)
        return result

    async def submit_traffic(self,owner,parameters,request_id,session_id=None):
        request=TrafficRequest.model_validate(parameters);request.validate_complete()
        record=await self.get_network(owner,request.network_id,session_id=session_id)
        if not record or record['parameters'].get('network_type')=='traffic':raise ValueError('请选择此会话中的有效路网')
        catalog=await self.source_catalog(owner,request.network_id)
        if request.source_sha256 and request.source_sha256!=catalog.source_sha256:raise JobConflictError('路网版本已改变，请重新确认车流参数')
        await self.traffic_input_files(owner,request.inputs,session_id)
        data={**request.model_dump(mode='json',exclude_none=True),'source_sha256':catalog.source_sha256,
            'network_type':'traffic','parent_network_id':request.network_id}
        return await self.submit_network(owner,data,request_id,session_id=session_id)

    async def list_traffic(self,owner,session_id=None):
        return await self.list_networks(owner,session_id=session_id,resource_type='traffic')
