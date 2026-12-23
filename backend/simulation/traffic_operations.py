"""Owner/session/version bound demand submission on the existing durable queue."""
import asyncio
import json
from backend.infrastructure.artifacts import file_sha256
from backend.skill_runtime.traffic_models import TrafficRequest
from backend.simulation.resources import JobConflictError

class TrafficOperations:
    async def demand_route_view(self, owner, session_id, network_id, digest, demand_id, payload):
        """Use a live confirmed revision for plans, or verified read-back evidence for results."""
        from backend.infrastructure.sumo.traffic_edit import preview_edit, route_digest
        from backend.infrastructure.sumo.demand_skills import checked_catalog
        from backend.service.demand_sources import resolve_source
        from backend.skill_runtime.demand_models import DemandEdit

        if payload is not None:
            files = await self.demand_files(owner, session_id, payload)
            model = DemandEdit.model_validate({**{k:v for k,v in payload.items() if k != 'output_dir'}, **files})
            catalog = await checked_catalog(model, self.skill_runtime)
            plan = await asyncio.to_thread(preview_edit, catalog, model.options())
            return plan['route_view']

        row, _, output_digest = await resolve_source(self, owner, session_id, 'source_demand', demand_id)
        params = row.get('parameters', {})
        if (params.get('method') != 'edit' or params.get('parent_network_id') != network_id
                or params.get('source_sha256') != digest or not params.get('route_plan_sha256')):
            raise JobConflictError('该车流未关联此路网版本的路线对比。')
        path = await self.artifact(owner, demand_id, 'metadata', session_id=session_id)

        def read_result():
            try:
                manifest = json.loads(path.read_text(encoding='utf-8')) if path else {}
                view = manifest['edit_result']['route_view']
                if (manifest['demand_sha256'] == output_digest
                        and route_digest(view) == params['route_plan_sha256']):
                    return view
            except (OSError, KeyError, ValueError, TypeError):
                pass
            raise JobConflictError('车流路线记录缺失或已变化，无法显示实际对比。')

        return await asyncio.to_thread(read_result)

    async def traffic_input_files(self,owner,inputs,session_id):
        result={}
        for role,reference in inputs.items():
            if role == 'zones' and reference.startswith('admin_'):
                from backend.infrastructure.sumo.traffic_preflight import MissingInput
                network_id = reference.removeprefix('admin_')
                record = await self.get_network(owner, network_id, session_id=session_id)
                if not record or record['parameters'].get('network_type', 'real') != 'real':
                    raise MissingInput('zones', '自动分区不属于当前会话的真实路网，请提供交通分区文件。')
                path = await self.artifact(owner, network_id, 'taz', session_id=session_id)
                expected = record['metadata'].get('admin_zones', {}).get('taz_sha256')
                if not path or await asyncio.to_thread(file_sha256, path) != expected:
                    raise MissingInput('zones', '自动分区已变化或缺失，请重新提供交通分区文件。')
                result[role] = str(path)
                continue
            record = await self.get_network(owner,reference,session_id=session_id) if role=='route_pool' else None
            if record:
                if record['parameters'].get('network_type')!='traffic':
                    raise ValueError('候选路线池必须是当前会话中的车流。')
                path=await self.artifact(owner,reference,'routes',session_id=session_id)
            else:
                id_=reference
                store=getattr(self,'upload_store',None)
                if store is None:raise ValueError('车流输入存储不可用')
                descriptor=await asyncio.to_thread(store.get_input,owner,id_,session_id)
                if descriptor['role']!=role:raise ValueError('输入资源角色与所需文件不符：'+role)
                path=await asyncio.to_thread(store.execution_path,owner,id_,session_id)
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

    async def demand_files(self, owner, session_id, params):
        from backend.service.demand_sources import resolve_source
        files = {}
        for kind, filename, hash_key in (('network','source_file','source_sha256'),
                                         ('demand','demand_file','demand_sha256')):
            _, path, digest = await resolve_source(
                self, owner, session_id, 'source_'+kind, params[kind+'_id'])
            if params.get(hash_key, digest) != digest:
                raise JobConflictError('源路网或车流版本已变化，请重新确认。')
            files[filename] = str(path)
            files[hash_key] = digest
        return files

    async def scenario_files(self, owner, session_id, params):
        files = await self.demand_files(owner,session_id,params)
        if params.get('stops_id'):
            data = await self.traffic_input_files(owner, {'stops':params['stops_id']}, session_id)
            files['stops_file'] = data['stops']
        poly = await self.artifact(owner,params['network_id'],'poly',session_id=session_id)
        if poly:
            files['poly_file'] = str(poly)
        return files

    async def submit_demand_edit(self, owner, payload, request_id, session_id):
        from backend.skill_runtime.demand_models import DemandEdit
        data = dict(payload)
        directory = data.pop('output_dir', None)
        files = await self.demand_files(owner, session_id, data)
        DemandEdit.model_validate({**data, **files})
        data.update(network_type='traffic', method='edit', parent_network_id=data['network_id'])
        if directory:
            data['output_dir'] = directory
        return await self.submit_network(owner, data, request_id, session_id=session_id)

    async def list_traffic(self,owner,session_id=None):
        return await self.list_networks(owner,session_id=session_id,resource_type='traffic')
