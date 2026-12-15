"""Owned artifact resolution for query and versioned edit operations."""
import asyncio
import hashlib
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.query_models import QueryRequest
from backend.skill_runtime.edit_models import EditParameters


class NetworkOperations:
    async def visualize_network(self,owner_id,network_id,parameters,session_id=None):
        from backend.skill_runtime.visualization_models import VisualizationRequest
        from backend.simulation.resources import JobConflictError
        request=VisualizationRequest.model_validate(parameters)
        record=await self.get_network(owner_id,network_id,session_id=session_id)
        if record is None:raise LookupError('找不到此会话中的路网。')
        target_bbox = None
        if request.operation == 'edit_target' or request.task_id or request.plan_fingerprint:
            from backend.repository.dialogue_state_repository import DialogueStateRepository
            async with self.session_factory() as session:state=await DialogueStateRepository(session).load(owner_id)
            if session_id:state.select_session(session_id)
            task=state.active_task
            if (request.operation != 'edit_target' or not session_id or not task or task.task_id!=request.task_id or task.step_id!='confirm'
                    or task.summary_fingerprint!=request.plan_fingerprint or task.slots.get('network_id')!=network_id):
                raise JobConflictError('修改计划已更新或结束，请使用最新确认消息，或查看已完成的实际对比。')
            from backend.task.flow.visualization import edit_preview
            expected = edit_preview(state)
            if (not expected or request.expected_source_sha256 != expected['expected_source_sha256']
                    or any(set(getattr(request, field)) != set(expected[field])
                           for field in ('edge_ids', 'lane_ids', 'junction_ids'))):
                raise JobConflictError('预览目标与当前修改计划不一致，请使用最新确认消息。')
            payload = task.slots['_edit_payload']
            if payload.get('operation') == 'crop':
                target_bbox = payload.get('bbox')
        catalog=await self.source_catalog(owner_id,network_id)
        if request.expected_source_sha256 and catalog.source_sha256!=request.expected_source_sha256:
            raise JobConflictError('路网版本已变化，请重新确认预览。')
        data=request.model_dump(exclude_none=True)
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
        return {**result.metadata['result'],'network_id':network_id,'filename':record.get('filename'),
            }

    async def submit_background(self,owner_id,network_id,request_id,session_id=None):
        record=await self.get_network(owner_id,network_id,session_id=session_id)
        if record is None:raise LookupError('找不到此会话中的路网。')
        catalog=await self.source_catalog(owner_id,network_id)
        if catalog._inverse is None:raise ValueError('此路网没有有效地理投影，不能附加真实环境背景。')
        points=[p for e in catalog.edges.values() for p in (catalog._geographic(catalog._geometry(e)) or [])]
        if not points:raise ValueError('此路网没有有效地理范围。')
        bbox=[min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)]
        # A single straight road may have a zero-width geographic envelope.
        for index in (0,1):
            if bbox[index] == bbox[index+2]:
                bbox[index]-=0.0001; bbox[index+2]+=0.0001
        return await self.submit_network(owner_id,{'network_type':'background','area_mode':'bbox','bbox':bbox,
            'include_background':True,'vehicle_classes':record['parameters'].get('vehicle_classes',['passenger']),
            'source_sha256':catalog.source_sha256,'parent_network_id':network_id},request_id,session_id=session_id)

    async def view_bundle(self,owner_id,network_id,style,session_id=None):
        import io,zipfile,xml.etree.ElementTree as ET
        if style not in {'simple','context'}:raise ValueError('未知显示样式')
        record=await self.get_network(owner_id,network_id,session_id=session_id)
        if record is None:raise LookupError('找不到路网。')
        net=await self.artifact(owner_id,network_id,'network')
        poly=await self.artifact(owner_id,network_id,'poly') if style=='context' else None
        if style=='context' and poly is None:raise ValueError('该路网暂无背景，请先补充背景。')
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
        by_id=[record for record in records if record['id']==reference]
        if by_id:return by_id
        return [record for record in records if reference in {
            record.get('filename'),record.get('name'),record.get('parameters',{}).get('network_name')}]

    async def source_catalog(self, owner_id, network_id):
        path = await self.artifact(owner_id, network_id, 'network')
        if path is None:
            raise ValueError('找不到此路网，或你无权访问。')
        osm = await self.artifact(owner_id, network_id, 'osm')
        catalog = await asyncio.to_thread(NetworkCatalog, path, osm)
        if osm and not catalog.summary()['named_edge_count']:
            from backend.infrastructure.sumo.network_names import legacy_name_overlay
            record = await self.get_network(owner_id,network_id)
            overlay = await legacy_name_overlay(catalog,record['parameters'],self.skill_runtime)
            catalog.apply_name_overlay(overlay)
        return catalog

    async def query_network(self, owner_id, network_id, parameters):
        request = QueryRequest.model_validate(parameters)
        path = await self.artifact(owner_id, network_id, 'network')
        if path is None:
            raise ValueError('找不到此路网，或你无权访问。')
        osm = await self.artifact(owner_id, network_id, 'osm')
        data = request.model_dump(exclude_none=True)
        data.update(source_file=str(path), osm_file=str(osm) if osm else None)
        if osm:
            catalog = await self.source_catalog(owner_id,network_id)
            data['name_overlay'] = {eid:{'name':details['name'],'aliases':details['aliases']} for eid in catalog.edges
                if (details:=catalog.road_details([eid])['matches'][0])['name']
                and any(e['source']=='verified_overlay' for e in details['name_sources'])}
        if request.operation == 'compare':
            other = await self.artifact(owner_id, request.other_network_id, 'network')
            if other is None:
                raise ValueError('找不到要对比的路网，或你无权访问。')
            data['other_file'] = str(other)
        result = await self.skill_runtime.invoke('network-query-skill', data)
        return result.metadata['result']

    async def submit_edit(self, owner_id, network_id, parameters, request_id,session_id=None):
        if session_id is not None and await self.get_network(owner_id,network_id,session_id=session_id) is None:
            raise ValueError('Source does not belong to the selected session')
        path = await self.artifact(owner_id, network_id, 'network')
        if path is None:
            raise ValueError('找不到源路网，或你无权访问。')
        model = EditParameters.model_validate({**parameters, 'source_file': str(path)})
        model.validate_complete()
        if hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest() != model.source_sha256:
            raise ValueError('源路网已发生变化，请重新查询并确认。')
        data = model.model_dump(mode='json', exclude_none=True)
        data.pop('source_file')
        data.pop('name_overlay',None)
        return await self.submit_network(owner_id, {**data, 'network_type':'edited',
            'parent_network_id': network_id}, request_id,session_id=session_id)
