"""Diagnostic only: report source choices through the API using isolated local fixtures."""
import test_demand_binding_api as base


class Audit(base.DemandBindingApi):
    async def report(self, name, msg, **ids):
        state=await self.state()
        task=state.active_task
        slots=task.slots if task else {}
        obj=state.focused_object
        focus=(obj.type,ids.get(obj.id,'other'),ids.get(obj.attributes.get('network_id'))) if obj else None
        ui=msg.get('interaction') or {}
        print('PROBE',name,'role=',(msg.get('upload') or {}).get('role'), 'kind=',ui.get('kind'),'numbered_lines=',sum(line.strip()[:1].isdigit() for line in (msg.get('text') or '').splitlines()), 'net=',ids.get(slots.get('network_id')), 'traffic=',ids.get(slots.get('demand_id')), 'focus=',focus, 'reply=',msg['text'].replace('\n',' ')[:51],flush=True)

    async def test_pair(self):
        a,_=await self.grid(3)
        b,_=await self.grid(4)
        da=await self.demand(a,3)
        db=await self.demand(b,8)
        ids={a:'A',b:'B',da:'A3',db:'B8'}
        q='traffic_query'
        op=dict(traffic_query_action='vehicle_total')
        first=await self.request(q,f'查询路网 {a} 车流 {da} 的车辆总数',network_id=a,demand_id=da,**op)
        self.assertIn('车辆总数：3 辆',first['text'])
        await self.report('query-1',first,**ids)
        await self.report('query-2',await self.request(q,'我想查询车流'),**ids)
        await self.chat(obj={'type':'demand','id':da})
        await self.report('query-2-types',await self.chat('车型分布'),**ids)
        await self.report('query-3',await self.request(q,'我想查询车流总数',**op),**ids)
        await self.report('query-B-only',await self.request(q,f'查询路网 {b} 的车流',network_id=b,**op),**ids)
        await self.report('query-B8',await self.request(q,f'查另一份车流 {db}',demand_id=db,**op),**ids)
        edit=await self.request('traffic_edit','这份车流翻倍',traffic_edit_operation='scale_global',factor=2)
        await self.report('edit-after-query',edit,**ids)
        edited=await self.finish(edit)
        ids[edited]='edited16'
        await self.report('edit-2',await self.request('traffic_edit','我想修改车流'),**ids)
        await self.chat('取消')
        await self.report('generation-after-pair',await self.request('traffic_generation','随机车流',method='random'),**ids)
        self.sid=await self.create()
        await self.report('new-session',await self.request(q,'我想查询车流'),**ids)

    async def test_network(self):
        dl='real_network_generation'
        a=await self.finish(await self.request(dl,'生成3乘3简化路网',network_type='simplified',nx=3,ny=3,road_length_m=100,lanes=1))
        ids={a:'A'}
        await self.report('download-2',await self.request(dl,'我想下载路网'),**ids)
        await self.chat('取消')
        await self.report('download-real',await self.request(dl,'我想下载真实路网',network_type='real'),**ids)
        await self.chat('取消')
        q='network_query'
        await self.report('query-net-1',await self.request(q,f'路网 {a} 概况',network_id=a,query_action='summary'),**ids)
        await self.report('query-net-2',await self.request(q,'我想查询路网'),**ids)
        await self.chat('取消')
        edit=await self.request('network_edit','修改刚才的路网限速',edit_operation='set_speed',speed_kmh=30,edge_ids=['A0A1'])
        await self.report('edit-net-1',edit,**ids)
        b=await self.finish(edit)
        ids[b]='B'
        await self.report('edit-net-2',await self.request('network_edit','我想修改路网'),**ids)
        await self.chat('取消')
        await self.chat(obj={'type':'network','id':a})
        await self.report('query-net-sidebar',await self.request(q,'路网概况',query_action='summary'),**ids)
        await self.report('query-net-stale',await self.request(q,'查询路网'),**ids)
        await self.chat('取消')
        await self.report('edit-net-stale',await self.request('network_edit','修改路网'),**ids)
        await self.chat('取消')
        await self.report('generate-stale',await self.request('traffic_generation','随机车流',method='random'),**ids)

    async def test_start_generation(self):
        a,_=await self.grid(3)
        ids={a:'A'}
        await self.chat(obj={'type':'network','id':a})
        await self.request('network_query','查询路网',query_action='summary')
        for method in ['random','od_pair','geo_od','taz_od','turn_ratio','detector','gps']:
            msg=await self.request('traffic_generation','生成车流',method=method)
            await self.report('gen-'+method,msg,**ids)
            await self.chat('取消')
        await self.report('gen-with-id',await self.request('traffic_generation','生成车流',method='random',network_id=a),**ids)
        await self.chat('取消')
        await self.report('gen-method',await self.request('traffic_generation','生成车流'),**ids)
        await self.report('gen-pick',await self.chat('1'),**ids)

    async def test_blank_pair(self):
        a,_=await self.grid(3)
        d=await self.demand(a,3)
        ids={a:'A',d:'A3'}
        await self.report('no-focus',await self.request('traffic_query','我想查询车流'),**ids)
        await self.chat('取消')
        await self.chat(obj={'type':'demand','id':d})
        await self.report('sidebar-demand',await self.request('traffic_query','我想查询车流'),**ids)
        await self.chat('取消')
        await self.report('after-cancel',await self.request('traffic_edit','我想修改车流'),**ids)
        await self.chat('取消')
        await self.report('switch-file',await self.request('traffic_query','我要更换车流',upload_role='source_demand'),**ids)
