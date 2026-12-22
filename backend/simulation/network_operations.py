"""Owned artifact resolution for query and versioned edit operations."""
import asyncio
from backend.skill_runtime.registry import default_registry
import hashlib
from backend.infrastructure.artifacts import file_sha256
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.query_models import QueryRequest
from backend.skill_runtime.edit_models import EditParameters


class NetworkOperations:
    async def import_network(self,owner,session_id,data,name,*,origin=None):
        from .network_import import import_network
        return await import_network(self,owner,session_id,data,name,origin=origin)

    async def has_real_network_source(self, owner_id, network_id):
        """An edited grid stays synthetic even when it happens to have coordinates."""
        visited = set()
        while network_id and network_id not in visited:
            visited.add(network_id)
            record = await self.get_network(owner_id, network_id)
            if record is None:
                return False
            parameters = record['parameters']
            network_type = parameters.get('network_type', 'real')
            if network_type != 'edited':
                return network_type == 'real'
            network_id = parameters.get('parent_network_id')
        return False

    async def visualize_network(self,owner_id,network_id,parameters,session_id=None):
        from backend.skill_runtime.visualization_models import VisualizationRequest
        from backend.simulation.resources import JobConflictError
        request=VisualizationRequest.model_validate(parameters)
        record=await self.get_network(owner_id,network_id,session_id=session_id)
        if record is None:raise LookupError('找不到此会话中的路网。')
        target_bbox = None
        payload = None
        routes = request.operation == 'traffic_routes'
        if routes and (not session_id or bool(request.demand_id) == bool(request.task_id)
                       or request.other_network_id or request.edge_ids or request.lane_ids or request.junction_ids):
            raise ValueError('请使用车流修改确认或结果中的路线入口。')
        if not routes and request.demand_id:
            raise ValueError('仅车流路线预览允许指定车流。')
        if request.operation == 'edit_target' or request.task_id or request.plan_fingerprint:
            from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
            async with self.session_factory() as session:state=await DialogueStateRepository(session).load(owner_id)
            if session_id:state.select_session(session_id)
            task=state.active_task
            if (not session_id or not task or task.task_id!=request.task_id or task.status!='waiting_approval'
                    or task.summary_fingerprint!=request.plan_fingerprint or task.slots.get('network_id')!=network_id):
                raise JobConflictError('修改计划已更新或结束，请使用最新确认消息，或查看已完成的实际对比。')
            from backend.agent.tools.edit_preview import edit_preview
            expected = edit_preview(state)
            if (not expected or request.operation != expected['operation']
                    or request.expected_source_sha256 != expected['expected_source_sha256']
                    or any(set(getattr(request, field)) != set(expected.get(field, []))
                           for field in ('edge_ids', 'lane_ids', 'junction_ids'))):
                raise JobConflictError('预览目标与当前修改计划不一致，请使用最新确认消息。')
            payload = task.payload
            if payload.get('operation') == 'crop':
                target_bbox = payload.get('bbox')
        catalog=await self.source_catalog(owner_id,network_id)
        if request.expected_source_sha256 and catalog.source_sha256!=request.expected_source_sha256:
            raise JobConflictError('路网版本已变化，请重新确认预览。')
        data=request.model_dump(exclude_none=True)
        if routes:
            route_view = await self.demand_route_view(owner_id, session_id, network_id, catalog.source_sha256,
                                                      request.demand_id, payload)
            data = dict(operation='network', expected_source_sha256=catalog.source_sha256)
        if target_bbox is not None: data['target_bbox'] = target_bbox
        osm=await self.artifact(owner_id,network_id,'osm')
        poly=await self.artifact(owner_id,network_id,'poly')
        data.update(source_file=str(catalog.path),osm_file=str(osm) if osm else None,background_file=str(poly) if poly else None)
        data['name_overlay']={eid:{'name':v['name'],'aliases':v['aliases']} for eid in catalog.edges
            if (v:=catalog.road_details([eid])['matches'][0])['name'] and any(s['source']=='verified_overlay' for s in v['name_sources'])}
        if request.operation=='diff':
            other=request.other_network_id or record['parameters'].get('parent_network_id')
            if not other or await self.get_network(owner_id,other,session_id=session_id) is None:
                raise LookupError('找不到此会话中的原路网版本。')
            data['other_file']=str(await self.artifact(owner_id,other,'network'))
        result=await self.skill_runtime.invoke('network-visualization-skill',data)
        if routes:
            result.metadata['result']['route_view'] = route_view
        if request.operation=='diff' and other==record['parameters'].get('parent_network_id'):
            view=result.metadata['result']
            plan=record['parameters']
            chosen=set(plan.get('edge_ids',[]))
            for link in plan.get('connections',[]):
                chosen.update((link['from_edge'],link['to_edge']))
            chosen.update(view['changes']['added_edges'])
            chosen.update(view['changes']['deleted_edges'])
            view['selected_edges']=sorted(chosen)
            view['related_edges']=sorted(view['changes']['changed_edges'].keys()-chosen)
        return {**result.metadata['result'],'network_id':network_id,'filename':record.get('filename'),
            }

    async def view_bundle(self,owner_id,network_id,style,session_id=None):
        import io,zipfile,xml.etree.ElementTree as ET
        if style not in {'simple','context'}:raise ValueError('未知显示样式')
        record=await self.get_network(owner_id,network_id,session_id=session_id)
        if record is None:raise LookupError('找不到路网。')
        net=await self.artifact(owner_id,network_id,'network')
        poly=await self.artifact(owner_id,network_id,'poly') if style=='context' else None
        if style=='context' and poly is None:raise ValueError('该路网暂无可用背景。')
        root=ET.Element('configuration');inputs=ET.SubElement(root,'input')
        ET.SubElement(inputs,'net-file',value=net.name)
        if poly:ET.SubElement(inputs,'additional-files',value=poly.name)
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(net.name,net.read_bytes())
            if poly:bundle.writestr(poly.name,poly.read_bytes())
            bundle.writestr('view.sumocfg',ET.tostring(root,encoding='utf-8',xml_declaration=True))
            bundle.writestr('README.txt','解压后用 sumo-gui -c view.sumocfg 打开。此包用于查看路网，尚未包含车流。\n')
        return stream.getvalue()

    async def matching_networks(self,owner_id,reference,session_id=None):
        """Resolve exact names only inside this owner's successful resources."""
        records=await self.list_networks(owner_id,**({'session_id':session_id} if session_id else {}))
        from backend.domain.resources import matching_resources
        return matching_resources(records, reference)

    async def source_catalog(self, owner_id, network_id):
        path = await self.artifact(owner_id, network_id, 'network')
        if path is None:
            raise ValueError('找不到此路网，或你无权访问。')
        osm = await self.artifact(owner_id, network_id, 'osm')
        catalog = await asyncio.to_thread(NetworkCatalog, path, osm)
        return catalog

    async def query_network(self, owner_id, network_id, parameters, session_id):
        request = QueryRequest.model_validate(parameters)
        path = await self.artifact(owner_id, network_id, 'network',session_id=session_id)
        if path is None:
            raise ValueError('找不到此路网，或你无权访问。')
        osm = await self.artifact(owner_id, network_id, 'osm',session_id=session_id)
        data = request.model_dump(exclude_none=True)
        data.update(source_file=str(path), osm_file=str(osm) if osm else None)
        if osm:
            catalog = await self.source_catalog(owner_id,network_id)
            data['name_overlay'] = {eid:{'name':details['name'],'aliases':details['aliases']} for eid in catalog.edges
                if (details:=catalog.road_details([eid])['matches'][0])['name']
                and any(e['source']=='verified_overlay' for e in details['name_sources'])}
        if request.operation == 'compare':
            other = await self.artifact(owner_id, request.other_network_id, 'network',session_id=session_id)
            if other is None:
                raise ValueError('找不到要对比的路网，或你无权访问。')
            data['other_file'] = str(other)
        result = await self.skill_runtime.invoke(default_registry().for_query('network_query').name, data)
        return result.metadata['result']

    async def verify_source(self, owner, network_id, session_id):
        import json
        from backend.persistence.models.network_record import NetworkRecord
        from backend.simulation.resources import owner_key
        from backend.service.path_inputs import checked_input
        async with self.session_factory() as session:
            row = await session.get(NetworkRecord, network_id)
            if not row or row.owner_id != owner_key(owner) or json.loads(row.parameters_json).get('session_id') != session_id:
                raise ValueError('源路网不属于当前会话。')
            meta = json.loads(row.metadata_json)
        if origin := meta.get('_local_origin'):
            _, data = await asyncio.to_thread(checked_input, origin)
            if hashlib.sha256(data).hexdigest() != meta.get('source_sha256'):
                raise ValueError('原路网已变更，请重新提供路网文件。')

    async def submit_edit(self, owner_id, network_id, parameters, request_id,session_id=None):
        if session_id is not None and await self.get_network(owner_id,network_id,session_id=session_id) is None:
            raise ValueError('Source does not belong to the selected session')
        try:
            await self.verify_source(owner_id, network_id, session_id)
        except OSError as exc:
            raise ValueError('请重新提供路网文件。') from exc
        path = await self.artifact(owner_id, network_id, 'network')
        if path is None:
            raise ValueError('找不到源路网，或你无权访问。')
        parameters=dict(parameters)
        output_dir=parameters.pop('output_dir',None)
        model = EditParameters.model_validate({**parameters, 'source_file': str(path)})
        model.validate_complete()
        if await asyncio.to_thread(file_sha256, path) != model.source_sha256:
            raise ValueError('源路网已发生变化，请重新查询并确认。')
        data = model.model_dump(mode='json', exclude_none=True)
        data.pop('source_file')
        data.pop('name_overlay',None)
        if output_dir:
            data['output_dir'] = output_dir
        return await self.submit_network(owner_id, {**data, 'network_type':'edited',
            'parent_network_id': network_id}, request_id,session_id=session_id)
