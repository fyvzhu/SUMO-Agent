"""Owned artifact resolution for query and versioned edit operations."""
import asyncio
import hashlib
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.query_models import QueryRequest
from backend.skill_runtime.edit_models import EditParameters


class NetworkOperations:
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
