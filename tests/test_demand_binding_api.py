"""Exercise paired browser inputs, local paths and session-scoped selection with SUMO."""

from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from helpers import JobCase, ROOT
from test_output_guidance import Planner

from backend.api.dependencies import get_dialogue_service, get_job_manager
from backend.api.router.network_router import router as network_router
from backend.api.router.chat_router import router as chat_router
from backend.api.router.traffic_router import router as traffic_router
from backend.api.router.upload_router import router as upload_router
from backend.config.config import settings
from backend.engine.builder import build_dialogue_engine
from backend.model.dialogue_state_record import DialogueStateRecord
from backend.repository.dialogue_state_repository import DialogueStateRepository
from backend.service.dialogue_service import DialogueService
from backend.simulation.resources import owner_key
from backend.skill_runtime.runtime import SkillRuntime
from backend.uploads.store import UploadStore


QUERY = ('traffic_query', {'traffic_query_action': 'vehicle_total'})
EDIT = ('traffic_edit', {'traffic_edit_operation': 'scale_global', 'factor': 2})
DEMAND = b'<routes><vehicle id="first" depart="0"><route edges="C0D0"/></vehicle></routes>'


class DemandBindingApi(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.created_rows.add((DialogueStateRecord, owner_key('alice')))
        self.manager.skill_runtime = SkillRuntime(ROOT / 'backend/sumo_skills', timeout_seconds=60)
        self.manager.upload_store = UploadStore(self.root / 'uploads')
        self.dialogue = build_dialogue_engine(job_manager=self.manager, planner=Planner([]))

        async def service():
            async with self.sessions() as session:
                yield DialogueService(DialogueStateRepository(session), self.dialogue)

        app = FastAPI()
        for router in (chat_router, traffic_router, upload_router, network_router):
            app.include_router(router)
        app.dependency_overrides[get_dialogue_service] = service
        app.dependency_overrides[get_job_manager] = lambda: self.manager
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
        self.sid = await self.create()

    async def create(self):
        response = await self.client.post('/api/sessions', json={'user_id':'alice'})
        return response.json()['session_id']

    async def chat(self, text=None, obj=None):
        result = await self.client.post('/api/chat', json={
            'user_id':'alice', 'session_id':self.sid, 'message_id':uuid4().hex, 'text':text, 'object':obj,
        })
        self.assertEqual(200, result.status_code, result.text)
        return result.json()['messages'][-1]

    async def upload(self, prompt, parts, mid=None):
        result = await self.client.post(
            '/api/uploads',
            data={'user_id':'alice', 'session_id':self.sid, 'message_id':mid or uuid4().hex,
                  'task_id':prompt['upload']['task_id']},
            files=[('file', part) for part in parts],
        )
        self.assertEqual(200, result.status_code, result.text)
        return result.json()['messages'][-1]

    async def state(self):
        async with self.sessions() as session:
            return await DialogueStateRepository(session).load('alice')

    async def grid(self, width):
        job = await self.manager.submit_network(
            'alice', dict(network_type='simplified', nx=width, ny=3, road_length_m=100, lanes=1),
            uuid4().hex, session_id=self.sid,
        )
        await self.manager._tasks[job['id']]
        path = await self.manager.artifact('alice', job['network_id'], 'network', session_id=self.sid)
        return job['network_id'], path


    async def request(self, flow, text, **slots):
        self.dialogue.turn_planner = Planner([(flow, slots)])
        return await self.chat(text)

    async def finish(self, prompt):
        self.assertEqual('confirm', prompt['interaction']['kind'], prompt['text'][:100])
        job=(await self.chat('确认'))['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        result=await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual(result['status'],'SUCCESS')
        return result['network_id']

    async def demand(self, nid, n):
        job=await self.manager.submit_traffic('alice',dict(method='od_pair',network_id=nid,origin='A0A1',destination='A1A2',vehicle_count=n,end=60),uuid4().hex,session_id=self.sid)
        await self.manager._tasks[job['id']]
        self.assertEqual((await self.manager.get_job('alice',job['id'],session_id=self.sid))['status'],'SUCCESS')
        return job['network_id']


    async def test_new_pair_requires_selection_even_when_model_copies_ids(self):
        a, _ = await self.grid(3)
        b, _ = await self.grid(4)
        da, db = await self.demand(a, 3), await self.demand(b, 8)
        q, op = QUERY
        old = dict(network_id=a, demand_id=da)
        first = await self.request(q, f'查询车流 {da}', demand_id=da, **op)
        self.assertIn('车辆总数：3 辆', first['text'])
        self.assertIn('.net.xml', first['text'])
        self.assertEqual(a, (await self.state()).focused_object.attributes['network_id'])
        prompt = await self.request(q, '我想查询车流', **old)
        self.assertEqual('source_demand', prompt['upload']['role'])
        self.assertFalse((await self.state()).active_task.resources)
        await self.chat('取消')
        prompt = await self.request(q, '我想查询车流总数', **op)
        self.assertEqual('source_demand', prompt['upload']['role'])
        only = await self.chat(obj={'type':'network','id':b})
        self.assertEqual('source_demand', only['upload']['role'])
        self.assertNotIn('demand_id', (await self.state()).active_task.slots)
        answer = await self.chat(obj={'type':'demand','id':db})
        self.assertIn('车辆总数：8 辆', answer['text'])
        # Sending a file to finish a task is not a second standalone sidebar send.
        fresh = await self.request(q, '我想查询车流总数', **op)
        self.assertEqual('source_demand', fresh['upload']['role'])
        await self.chat('取消')
        same = await self.request(q, '沿用刚才的路网和车流查询车辆总数', **old, **op)
        self.assertIn('车辆总数：8 辆', same['text'])
        only_net = await self.request(q, '只沿用刚才的路网查询车流', **old, **op)
        self.assertEqual('source_demand', only_net['upload']['role'])
        self.assertEqual(b, (await self.state()).active_task.slots['network_id'])
        await self.chat('取消')
        edit = await self.request('traffic_edit','将这份车流翻倍',**EDIT[1])
        self.assertIn('16', edit['text'])
        await self.finish(edit)
        again = await self.request('traffic_edit','我想修改车流')
        self.assertEqual('source_demand',again['upload']['role'])
        self.assertFalse((await self.state()).active_task.resources)

    async def test_sole_network_stale_focus_and_explicit_reuse(self):
        net, _ = await self.grid(3)
        for flow in ('network_query', 'network_edit'):
            with self.subTest(flow=flow):
                ask = await self.request(flow,'操作路网')
                self.assertEqual('source_network', ask['upload']['role'])
                self.assertEqual(1,len(ask['interaction']['choices']))
                await self.chat('取消')
        await self.chat(obj={'type':'network','id':net})
        answer = await self.request('network_query','路网概况',query_action='summary')
        self.assertIsNone(answer.get('upload'))
        self.assertIsNone((await self.state()).active_task)
        for flow in ('network_query','network_edit','traffic_generation'):
            with self.subTest(stale=flow):
                slots = dict(method='random') if flow == 'traffic_generation' else {}
                ask = await self.request(flow,'本次任务',network_id=net,**slots)
                self.assertEqual('source_network',ask['upload']['role'])
                await self.chat('取消')
        msg = await self.request('traffic_generation','使用刚才的路网生成随机车流',method='random')
        self.assertIn('车流程度',msg['text'])
        self.assertEqual(net,(await self.state()).active_task.slots['network_id'])

    async def test_uploaded_demand_does_not_inherit_derived_parent(self):
        nid, _ = await self.grid(4)
        did = await self.demand(nid, 3)
        await self.chat(obj={'type':'demand','id':did})
        menu = await self.request('traffic_query', '查询车流')
        self.assertIn('匹配校验通过', menu['text'])
        replace = await self.chat('更换车流')
        prompt = await self.upload(replace, [('other.rou.xml', DEMAND)])
        self.assertEqual('source_network', prompt['upload']['role'])
        self.assertNotIn('network_id', (await self.state()).active_task.slots)
        menu = await self.chat(obj={'type':'network','id':nid})
        self.assertIn('匹配校验通过', menu['text'])
        self.assertIn('车辆总数：1 辆', (await self.chat('1'))['text'])

    async def test_edge_od_path_sidebar_and_switch_to_single(self):
        net,_ = await self.grid(3)
        self.dialogue.turn_planner = Planner([
            ('traffic_generation',dict(network_id=net,method='od_pair',upload_role='edge_od')),
            (None,dict(origin='bottom0A0',destination='C2top2',vehicle_count=3))])
        prompt = await self.chat('路网 ' + net + '，上传多组 Edge OD 生成车流')
        self.assertEqual('edge_od',prompt['upload']['role'])
        local = self.root/'本地 OD.csv'
        local.write_bytes(b'origin_edge,destination_edge,rate_vph\nbottom0A0,C2top2,100\nleft1A1,C1right1,200\n')
        with patch.object(settings,'local_input_roots',str(self.root)):
            confirm = await self.chat(str(local))
        self.assertIn('2 组', confirm['text'])
        self.assertIn('0–3600', confirm['text'])
        batch = (await self.state()).active_task
        ref = batch.payload['inputs']['edge_od']
        single = await self.chat('改成单组 bottom0A0 到 C2top2 共3辆')
        self.assertIn('车辆总数：3 辆',single['text'])
        self.assertNotIn('edge_od',(await self.state()).active_task.resources)
        reused = await self.chat(obj={'type':'demand_input','id':ref})
        self.assertIn('2 组',reused['text'])
        self.assertNotIn('车辆总数：3 辆',reused['text'])
        self.assertEqual([],await self.manager.list_traffic('alice',self.sid))

    async def test_edge_od_upload_retry_confirm_and_publish(self):
        net,_ = await self.grid(3)
        self.dialogue.turn_planner = Planner([('traffic_generation',dict(network_id=net))])
        menu = await self.chat('路网 ' + net + '，生成车流')
        self.assertIn('指定起终点（Edge ID）',menu['text'])
        prompt = await self.chat('2')
        self.assertIn('起点道路',prompt['text'])
        self.assertEqual('.csv',prompt['upload']['accept'])
        data = b'origin_edge,destination_edge,begin,end,vehicle_count\nbottom0A0,C2top2,0,60,3\nleft1A1,C1right1,3600,3660,5\n'
        for bad in (data.replace(b'left1A1',b'A1'), data.replace(b',5',b',0')):
            prompt = await self.upload(prompt,[('bad.csv',bad)])
            self.assertIn('第3行',prompt['text'])
            self.assertEqual('edge_od',prompt['upload']['role'])
        confirm = await self.upload(prompt, [('od.csv',data)])
        for text in ('指定起终点（Edge ID）','2 组','8 辆','0–3660 秒','确认'):
            self.assertIn(text,confirm['text'])
        task = (await self.state()).active_task
        self.assertNotIn('origin',task.payload)
        self.assertEqual([],await self.manager.list_traffic('alice',self.sid))
        job = (await self.chat('确认'))['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        row = await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual('SUCCESS',row['status'],row)
        resource, = await self.manager.list_traffic('alice',self.sid)
        self.assertEqual(8,resource['metadata']['vehicle_count'])
        self.assertEqual(2,resource['metadata']['traffic_validation']['input_records'])
        self.assertEqual(task.payload['inputs'],resource['parameters']['inputs'])
        with self.assertRaises(ValueError):
            await self.manager.traffic_input_files('alice',task.payload['inputs'],await self.create())

    async def test_multipart_mismatch_replace_network_only_then_edit(self):
        self.dialogue.turn_planner = Planner([EDIT])
        _, wrong = await self.grid(3)
        correct_id, _ = await self.grid(4)
        prompt = await self.chat('将车流扩大到两倍')
        parts = [('traffic.rou.xml',DEMAND), ('wrong.net.xml',wrong.read_bytes())]
        retry = await self.upload(prompt, parts, 'upload')
        self.assertIn('C0D0', retry['text'])
        self.assertEqual(retry, await self.upload(prompt, parts, 'upload'))
        before = (await self.state()).active_task
        reply = await self.chat(obj={'type':'network','id':correct_id})
        self.assertEqual('confirm', reply['interaction']['kind'], reply)
        after = (await self.state()).active_task
        self.assertEqual(before.slots['demand_id'], after.slots['demand_id'])
        self.assertEqual(2, after.slots['factor'])
        self.assertEqual([], await self.manager.list_traffic('alice',self.sid))
        result = await self.chat('确认')
        job = result['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        row = await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual('SUCCESS', row['status'], row)
        resources = await self.manager.list_traffic('alice',self.sid)
        self.assertEqual(2, resources[0]['metadata']['vehicle_count'])
        self.assertEqual(DEMAND,self.manager.upload_store.input_path('alice',after.slots['demand_id'],self.sid).read_bytes())

    async def test_partial_upload_repair_then_reuse_and_isolation(self):
        self.dialogue.turn_planner = Planner([QUERY, QUERY])
        _, net = await self.grid(4)
        prompt = await self.chat('查询车流信息')
        retry = await self.upload(prompt, [('net.net.xml', net.read_bytes()), ('bad.rou.xml', b'<net/>')])
        self.assertEqual('source_demand', retry['upload']['role'])
        before = (await self.state()).active_task
        self.assertIn('network_id', before.slots)
        self.assertNotIn('demand_id', before.slots)
        result = await self.upload(retry, [('valid.rou.xml',DEMAND)])
        self.assertIn('1 辆', result['text'])
        self.assertIn('1 辆', (await self.chat('继续查询'))['text'])
        focus = (await self.state()).focused_object
        self.assertEqual(before.slots['network_id'],focus.attributes['network_id'])
        self.sid = await self.create()
        denied = await self.chat(obj={'type':'demand_input', 'id':focus.id})
        self.assertIn('无权',denied['text'])
        self.assertIsNone((await self.state()).focused_object)

    async def test_consecutive_sidebar_selections_allow_both_orders_before_query(self):
        self.dialogue.turn_planner = Planner([QUERY, QUERY])
        source_id, _ = await self.grid(4)
        demand = self.manager.upload_store.create_input(
            'alice', self.sid, 'previous-task', 'source_demand', DEMAND, 'traffic.rou.xml'
        )
        network_obj = {'type': 'network', 'id': source_id}
        demand_obj = {'type': 'demand_input', 'id': demand['id']}
        for pair in ((network_obj, demand_obj), (demand_obj, network_obj)):
            for obj in pair:
                await self.chat(obj=obj)
            reply = await self.chat('查询车辆总数')
            self.assertIn('1 辆', reply['text'])
            self.assertEqual(source_id, (await self.state()).focused_object.attributes['network_id'])

    async def test_mismatch_replace_demand_revoke_confirmation_and_recheck_original(self):
        self.dialogue.turn_planner = Planner([EDIT])
        _, net = await self.grid(4)
        prompt = await self.chat('将车流翻倍')
        bad = DEMAND.replace(b'C0D0', b'unknown_edge')
        retry = await self.upload(prompt, [('net.net.xml', net.read_bytes()), ('bad.rou.xml', bad)])
        self.assertIn('unknown_edge',retry['text'])
        before = (await self.state()).active_task
        shared = self.root / 'shared'
        shared.mkdir()
        demand = shared / 'test 车流.rou.xml'
        with patch.object(settings,'local_input_roots',str(shared)):
            demand.write_bytes(DEMAND)
            confirm = await self.chat(str(demand))
            self.assertEqual('confirm', confirm['interaction']['kind'], confirm)
            after = (await self.state()).active_task
            self.assertEqual(before.slots['network_id'],after.slots['network_id'])
            self.assertNotEqual(before.slots['demand_id'],after.slots['demand_id'])
            demand.write_bytes(bad)
            reply = await self.chat('确认')
            task = (await self.state()).active_task
            self.assertIsNotNone(reply['upload'])
            self.assertIsNone(task.confirmed_fingerprint)
            self.assertEqual([], await self.manager.list_traffic('alice', self.sid))
            self.assertEqual(bad, demand.read_bytes())
            self.assertEqual(DEMAND, self.manager.upload_store.input_path(
                'alice', after.slots['demand_id'], self.sid
            ).read_bytes())

    async def test_local_missing_file_keeps_network_and_accepts_demand_only(self):
        self.dialogue.turn_planner = Planner([QUERY])
        source_id, net = await self.grid(4)
        shared = self.root / 'shared'
        shared.mkdir()
        demand = shared / 'test 车流.rou.xml'
        with patch.object(settings,'local_input_roots',str(shared)):
            prompt = await self.chat(f'查询 {demand} 和 {net} 的车流')
            self.assertEqual('source_demand', prompt['upload']['role'])
            self.assertEqual(source_id,(await self.state()).active_task.slots['network_id'])
            demand.write_bytes(DEMAND)
            result = await self.chat(str(demand))
            self.assertIn('1 辆', result['text'])

    async def test_generated_dependency_resumes_once_and_history_keeps_chart(self):
        net, _ = await self.grid(3)
        self.dialogue.turn_planner = Planner([
            QUERY, ('traffic_generation', dict(network_id=net, method='od_pair', origin='A0A1',
                                                destination='A1A2', vehicle_count=3, end=60))])
        await self.chat('车流有多少辆')
        await self.chat('路网 ' + net + '，先生成车流')
        await self.chat('确认')
        job = (await self.state()).active_task.waiting_job['job_id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        async with self.sessions() as session:
            service = DialogueService(DialogueStateRepository(session), self.dialogue)
            self.assertTrue(await service.resume_job('alice', self.sid, job))
            self.assertFalse(await service.resume_job('alice', self.sid, job))
        self.assertIsNone((await self.state()).active_task)
        history = await self.client.get('/api/chat/history', params={'user_id':'alice','session_id':self.sid})
        result = history.json()['messages'][-1]
        self.assertIn('3 辆', result['text'])
        self.assertEqual('heatmap', result['chart']['kind'])

    async def test_generated_selection_and_registered_path_recover_parent(self):
        self.dialogue.turn_planner = Planner([QUERY,QUERY,QUERY])
        source_id, _ = await self.grid(4)
        job = await self.manager.submit_traffic(
            'alice',dict(network_id=source_id, method='random', vehicle_count=3, end=60),
            uuid4().hex, session_id=self.sid,
        )
        await self.manager._tasks[job['id']]
        routes = await self.manager.artifact('alice',job['network_id'],'routes',session_id=self.sid)
        await self.chat(obj={'type':'demand','id':job['network_id'],'attributes':{'network_id':'forged'}})
        import xml.etree.ElementTree as ET
        planned = len(ET.parse(routes).getroot().findall('vehicle'))
        self.assertGreater(planned, 0)
        self.assertIn(f'{planned} 辆', (await self.chat('查询这份车流'))['text'])
        self.assertEqual(source_id, (await self.state()).focused_object.attributes['network_id'])
        self.assertIn(f'{planned} 辆', (await self.chat('查询车流 ' + str(routes)))['text'])
        self.sid = await self.create()
        denied = await self.chat('查询车流 ' + str(routes))
        self.assertIsNotNone(denied['upload'])
        self.assertNotIn('demand_id', (await self.state()).active_task.slots)

    async def admin_net(self):
        from test_admin_zones import BOX, osm_fixture
        from backend.infrastructure.sumo.real_network import OSM_MAP_ENDPOINT
        with patch('backend.infrastructure.sumo.real_network._download_osm', return_value=(osm_fixture(),OSM_MAP_ENDPOINT)):
            job = await self.manager.submit_network('alice',dict(network_type='real',area_mode='bbox',bbox=BOX),
                                                    uuid4().hex,session_id=self.sid)
            await self.manager._tasks[job['id']]
        row = await self.manager.get_job('alice',job['id'],session_id=self.sid)
        self.assertEqual('SUCCESS',row['status'],row)
        net = job['network_id']
        self.dialogue.turn_planner=Planner([('traffic_generation',dict(method='taz_od',network_id=net))])
        return net, await self.chat('路网 ' + net + '，生成交通分区 OD 矩阵车流')

    async def test_admin_auto_generate_and_download(self):
        net,prompt=await self.admin_net()
        self.assertIn('行政分区',prompt['text'])
        self.assertIn('共 2 个分区',prompt['text'])
        self.assertEqual('od_matrix',prompt['upload']['role'])
        self.assertIn('zones',prompt['upload']['roles'])
        for kind,mime in dict(taz='application/xml',zones_shp='application/zip',
                              zones_geojson='application/geo+json',zone_ids='text/csv').items():
            url=f'/api/networks/{net}/artifacts/{kind}'
            for owner,sid,code in [('alice',self.sid,200),('other',self.sid,404),('alice','other',404)]:
                resp=await self.client.get(url,params=dict(user_id=owner,session_id=sid))
                self.assertEqual(code,resp.status_code)
                if code==200:
                    self.assertIn(mime,resp.headers['content-type'])
                    self.assertTrue(resp.content)
        csv=b'origin_zone,destination_zone,begin,end,vehicle_count\nosm_100,osm_200,0,300,6\n'
        again=await self.upload(prompt,[('od.csv',csv.replace(b'osm_200',b'unknown'))])
        self.assertIn('不匹配',again['text'])
        confirm=await self.upload(again,[('od.csv',csv)])
        self.assertIn('分区来源',confirm['text'])
        self.assertEqual([],await self.manager.list_traffic('alice',self.sid))
        job=(await self.chat('确认'))['object']['id']
        if job in self.manager._tasks:await self.manager._tasks[job]
        row=await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual('SUCCESS',row['status'],row)
        resource,=await self.manager.list_traffic('alice',self.sid)
        self.assertEqual(6,resource['metadata']['vehicle_count'])
        self.assertEqual('admin_'+net,resource['parameters']['inputs']['zones'])
        with self.assertRaises(ValueError):
            await self.manager.traffic_input_files('alice',{'zones':'admin_'+net},'other')

    async def test_admin_override(self):
        net,prompt=await self.admin_net()
        path=await self.manager.artifact('alice',net,'taz',session_id=self.sid)
        custom=path.read_bytes().replace(b'osm_',b'custom_')
        path.write_bytes(custom)
        with self.assertRaisesRegex(ValueError,'自动分区已变化'):
            await self.manager.traffic_input_files('alice',{'zones':'admin_'+net},self.sid)
        csv=b'origin_zone,destination_zone,begin,end,vehicle_count\ncustom_100,custom_200,0,300,5\n'
        confirm=await self.upload(prompt,[('od.csv',csv),('custom.taz.xml',custom)])
        self.assertIn('确认',confirm['text'])
        self.assertNotIn('分区来源',confirm['text'])
        self.assertNotEqual('admin_'+net,(await self.state()).active_task.payload['inputs']['zones'])

    async def test_admin_optional_and_never_for_grid(self):
        with patch('backend.infrastructure.sumo.admin_zones.build',side_effect=RuntimeError('bad boundary')) as build:
            net,prompt=await self.admin_net()
            self.assertEqual('zones',prompt['upload']['role'])
            self.assertIsNotNone(await self.manager.artifact('alice',net,'network',session_id=self.sid))
            grid,_=await self.grid(3)
            self.assertIsNone(await self.manager.artifact('alice',grid,'taz',session_id=self.sid))
            build.assert_called_once()


    async def start_generation(self, method):
        nid, _ = await self.grid(3)
        self.dialogue.turn_planner = Planner([('traffic_generation', dict(method=method, network_id=nid)), (None,{})])
        return await self.chat('路网 ' + nid + '，生成车流')

    async def test_all_generation_methods_ask_after_query(self):
        nid, _ = await self.grid(3)
        await self.chat(obj={'type': 'network', 'id': nid})
        await self.request('network_query', '路网概况', query_action='summary')
        self.assertIsNone((await self.state()).active_task)
        for method in ('random', 'od_pair', 'geo_od', 'taz_od', 'turn_ratio', 'detector', 'gps'):
            with self.subTest(method=method):
                msg = await self.request('traffic_generation', '生成车流', method=method, network_id=nid)
                self.assertEqual('source_network', msg['upload']['role'])
                self.assertNotIn('network_id', (await self.state()).active_task.slots)
                await self.chat('取消')
        menu = await self.request('traffic_generation', '生成车流')
        self.assertIn('请选择车流生成方式', menu['text'])
        self.assertEqual('source_network', (await self.chat('1'))['upload']['role'])

    async def test_fresh_download_and_edit_after_publishing(self):
        flow = 'real_network_generation'
        nid = await self.finish(await self.request(
            flow, '生成3乘3简化路网', network_type='simplified', nx=3, ny=3, road_length_m=100, lanes=1,
        ))
        await self.request(flow, '我想下载路网')
        task = (await self.state()).active_task
        self.assertEqual('choose_type', task.step_id)
        self.assertNotIn('nx', task.slots)
        await self.chat('取消')
        await self.chat(obj={'type': 'network', 'id': nid})
        edit = await self.request('network_edit', '修改限速', edit_operation='set_speed',
                                  speed_kmh=30, edge_ids=['A0A1'])
        updated = await self.finish(edit)
        self.assertNotEqual(nid, updated)
        again = await self.request('network_edit', '我想修改路网')
        self.assertEqual('source_network', again['upload']['role'])
        self.assertEqual(2, len(again['interaction']['choices']))
        self.assertFalse((await self.state()).active_task.resources)

    async def test_second_generation_asks_even_with_one_network(self):
        nid, _ = await self.grid(3)
        opts = dict(method='od_pair',origin='bottom0A0',destination='C2top2',vehicle_count=3)
        self.dialogue.turn_planner = Planner([('traffic_generation',{**opts,'network_id':nid}),('traffic_generation',opts)])
        first = await self.chat('路网 ' + nid + '，指定起终点生成车流')
        self.assertEqual('confirm', first['interaction']['kind'])
        job = (await self.chat('确认'))['object']['id']
        if job in self.manager._tasks:
            await self.manager._tasks[job]
        result = await self.manager.get_job('alice',job,session_id=self.sid)
        self.assertEqual('SUCCESS',result['status'],result)
        ask = await self.chat('再生成车流')
        self.assertEqual('source_network', ask['upload']['role'])
        self.assertFalse((await self.state()).active_task.slots.get('network_id'))
        selected = await self.chat('1')
        self.assertEqual('confirm', selected['interaction']['kind'])
        self.assertEqual(nid, (await self.state()).active_task.payload['network_id'])

    async def test_partial_upload_early_confirmation_and_repair(self):
        prompt = await self.start_generation('detector')
        more = await self.upload(prompt,[('bad.csv', b'oops\nbad\n'), FILES['counts']])
        self.assertEqual('detectors', more['upload']['role'])
        early = await self.chat('确认')
        self.assertIn('未提交', early['text'])
        self.assertEqual('detectors', early['upload']['role'])
        self.assertIn('映射', early['text'])
        self.assertEqual({'counts'},set((await self.state()).active_task.slots['inputs']))
        confirm = await self.upload(early,[FILES['detectors']])
        self.assertEqual('confirm',confirm['interaction']['kind'])

    async def test_bad_pairs_repair_one_file_only(self):
        for method, good, fix, before, after in [
            ('detector','counts','detectors',b'D01',b'D02'),
            ('turn_ratio','inflows','turns',b'A0A1',b'C2top2'),
            ('taz_od','zones','od_matrix',b'two',b'absent'),
        ]:
            with self.subTest(method=method):
                self.sid = await self.create()
                prompt = await self.start_generation(method)
                name, body = FILES[fix]
                more = await self.upload(prompt,[(name,body.replace(before,after)), FILES[good]])
                self.assertEqual(fix, more['upload']['role'], more)
                task = (await self.state()).active_task
                self.assertFalse(task.confirmed_fingerprint)
                kept = task.slots['inputs'][good]
                confirm = await self.upload(more,[FILES[fix]])
                self.assertEqual('confirm',confirm['interaction']['kind'],confirm)
                self.assertEqual(kept,(await self.state()).active_task.slots['inputs'][good])

    async def test_sidebar_before_method_then_change_network_on_next_run(self):
        nid, _ = await self.grid(3)
        self.dialogue.turn_planner = Planner([
            ('traffic_generation',{}),
            ('traffic_generation',dict(method='detector')),
        ])
        await self.chat(obj={'type':'network','id':nid})
        menu = await self.chat('生成车流')
        self.assertIn('生成方式',menu['text'])
        prompt = await self.chat('6')
        self.assertEqual('counts', prompt['upload']['role'])
        self.assertEqual(nid,(await self.state()).active_task.slots['network_id'])
        await self.chat('取消')
        _, other = await self.grid(4)
        ask = await self.chat('再按检测器生成车流')
        self.assertEqual('source_network',ask['upload']['role'])
        self.assertEqual(2,len(ask['interaction']['choices']))
        prompt = await self.upload(ask,[('other.net.xml',other.read_bytes())])
        self.assertEqual('counts',prompt['upload']['role'])
        summary = await self.upload(prompt,[FILES['edge']])
        self.assertIn('other.net.xml',summary['text'])
        self.assertNotEqual(nid,(await self.state()).active_task.payload['network_id'])

    async def test_turn_partial_paths_then_complete(self):
        prompt = await self.start_generation('turn_ratio')
        self.assertTrue(prompt['upload']['multiple'])
        local = self.root/'turn.csv'
        local.write_bytes(FILES['turns'][1])
        invalid = self.root/'broken.csv'
        invalid.write_bytes(b'wrong\\n1\\n')
        with patch.object(settings,'local_input_roots',str(self.root)):
            more = await self.chat(f'"{local}"、"{invalid}"')
        self.assertEqual('inflows',more['upload']['role'],more)
        self.assertEqual({'turns'},set((await self.state()).active_task.slots['inputs']))
        confirm = await self.upload(more,[FILES['inflows']])
        self.assertEqual('confirm',confirm['interaction']['kind'])

    async def test_detector_mapping_first_and_xml(self):
        prompt = await self.start_generation('detector')
        more = await self.upload(prompt,[('mapping.xml',b'<detectors><detectorDefinition id="D01" lane="bottom0A0_0" pos="20"/></detectors>')])
        self.assertEqual('counts',more['upload']['role'])
        self.assertIn('检测器位置映射',[entry['label'] for entry in more['interaction']['files'] if entry['provided']])
        confirm = await self.upload(more,[FILES['counts']])
        self.assertEqual('confirm',confirm['interaction']['kind'])

    async def test_empty_first_input_and_no_job_on_early_confirmation(self):
        prompt = await self.start_generation('turn_ratio')
        more = await self.upload(prompt,[('empty.csv',b''),FILES['inflows']])
        self.assertEqual('turns',more['upload']['role'])
        early = await self.chat('确认')
        self.assertNotEqual(more['upload']['task_id'],early['upload']['task_id'])
        self.assertIn('转向比例',early['text'])
        self.assertEqual([],await self.manager.list_traffic('alice',self.sid))
        confirm = await self.upload(early,[FILES['turns']])
        self.assertEqual('confirm',confirm['interaction']['kind'])

    async def test_ambiguous_duplicates_do_not_overwrite_one_another(self):
        prompt = await self.start_generation('turn_ratio')
        other = ('second.csv', FILES['turns'][1].replace(b'A0A1',b'C2top2'))
        more = await self.upload(prompt,[FILES['turns'],FILES['inflows'],other])
        self.assertEqual('turns',more['upload']['role'])
        self.assertEqual({'inflows'},set((await self.state()).active_task.slots['inputs']))


FILES = {
    'counts':('counts.csv', b'detector_id,begin,end,count\nD01,0,60,5\n'),
    'edge':('edge.csv', b'edge_id,begin,end,count\nbottom0A0,0,60,5\n'),
    'detectors':('mapping.csv', b'detector_id,edge_id,lane_id,pos_m\nD01,bottom0A0,bottom0A0_0,20\n'),
    'inflows':('entrance.csv', b'source_edge,begin,end,vehicle_count\nbottom0A0,0,60,5\n'),
    'turns':('turn.csv', b'from_edge,to_edge,begin,end,probability\nbottom0A0,A0A1,0,60,1\n'),
    'zones':('zones.taz.xml',b'<tazs><taz id="one" edges="bottom0A0"/><taz id="two" edges="C2top2"/></tazs>'),
    'od_matrix':('od.csv', b'origin_zone,destination_zone,begin,end,vehicle_count\none,two,0,60,5\n'),
}
