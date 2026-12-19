"""Real generation -> query -> confirmation -> queued edit on the isolated test database."""
import unittest
from uuid import uuid4
from xml.etree import ElementTree as ET
from helpers import ROOT, JobCase
from test_network_operations_flow import Planner
from backend.domain.messages import BotMessage, MessageType, UserMessage
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.skill_runtime.loader import load_manifest
from backend.skill_runtime.runtime import SkillRuntime
from backend.plan.schema import build_decision_schema
from backend.task.flow.loader import FlowLoader, YAML_PATH


class DemandContractTests(unittest.TestCase):
    def test_decision_contains_typed_mix_no_chart_configuration(self):
        flows = FlowLoader().load(YAML_PATH)
        schema = build_decision_schema(flows, 'traffic_edit')
        mix = [{'vehicle_class':'passenger','percentage':70}, {'vehicle_class':'truck','percentage':30}]
        command = dict(command='set_slots', slots=dict(traffic_edit_operation='redistribute_vehicle_mix', vehicle_mix=mix))
        parsed = schema.model_validate(dict(routes=['task'], commands=[command]))
        self.assertEqual(mix, parsed.commands[0].slots.model_dump(exclude_none=True)['vehicle_mix'])
        with self.assertRaises(ValueError):
            schema.model_validate(dict(routes=['task'], commands=[dict(command='set_slots', slots={'vehicle_mix':[3]})]))
        for name in ('traffic_edit','traffic_query'):
            self.assertNotIn('chart', {s.name for s in flows.get_flow_by_id(name).slots})
            load_manifest(ROOT/'backend/sumo_skills',name.replace('_','-')+'-skill')

    def test_chart_survives_message_serialization(self):
        raw = {'text':'发车时间','chart':{'kind':'bar','values':[1,3]}}
        self.assertEqual(raw['chart'],BotMessage.from_dict(raw).to_dict()['chart'])


class DemandFlowTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.manager.skill_runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
        self.state=DialogueState('alice')
        self.sid=self.state.new_session().session_id
        job=await self.manager.submit_network('alice',dict(network_type='simplified',nx=3,ny=3,road_length_m=100,lanes=2),'source',session_id=self.sid)
        await self.manager._tasks[job['id']]
        self.net=job['network_id']
        demand=await self.manager.submit_traffic('alice',dict(method='od_pair',network_id=self.net,origin='A0A1',destination='A1A2',vehicle_count=10,end=60),'demand',session_id=self.sid)
        await self.manager._tasks[demand['id']]
        self.did=demand['network_id']
        self.source=await self.manager.artifact('alice',self.did,'routes',session_id=self.sid)
        self.before=self.source.read_bytes()

    async def turn(self,text):
        msg=UserMessage('alice',uuid4().hex,MessageType.TEXT,text=text,session_id=self.sid)
        result=await self.dialogue.handle_dialogue(self.state,msg)
        return result.messages

    def start(self,flow,*updates):
        self.dialogue=build_dialogue_engine(job_manager=self.manager,planner=Planner(flow,updates))

    def agent_start(self,flow,slots,roles):
        import json
        from structured_fakes import StructuredFakeListChatModel
        commands=[dict(command='start_flow',flow=flow),dict(command='set_slots',slots=dict(demand_id=self.did,**slots))]
        llm=StructuredFakeListChatModel(responses=[json.dumps(dict(task=dict(commands=commands)))],role_responses=roles)
        self.dialogue=build_dialogue_engine(job_manager=self.manager,llm=llm)
        return llm

    async def test_agent_reroute_preview_then_choice(self):
        from test_task_agent import decision
        demand = await self.manager.submit_traffic('alice', dict(method='od_pair', network_id=self.net,
            origin='left1A1',destination='C1right1',vehicle_count=10,end=60),'preview',session_id=self.sid)
        await self.manager._tasks[demand['id']]
        self.did = demand['network_id']
        self.agent_start('traffic_edit', dict(road_name='A1B1', factor=0.5), {
            'AgentDecision': [decision('preview', 'preview_reroute'), decision('finish')]})
        msg = await self.turn('让车流 ' + self.did + ' 途经 A1B1 的车辆减少一半')
        self.assertTrue(any('绕行预估（未执行）' in m.text and '本次选中 5 辆' in m.text for m in msg))
        self.assertIn('保留全网车辆总数', msg[-1].text)
        self.assertFalse(self.state.active_task.payload)
        reply = await self.turn('2')
        self.assertIn('请确认车流修改参数', reply[-1].text)
        self.assertEqual('reroute', self.state.active_task.payload['operation'])
        self.assertEqual(50, self.state.active_task.payload['percentage'])
        self.assertNotIn('factor', self.state.active_task.slots)
        self.assertFalse(self.state.active_task.confirmed_fingerprint)

    async def test_agent_feasibility(self):
        from unittest.mock import patch
        demand = await self.manager.submit_traffic('alice', dict(method='od_pair', network_id=self.net,
            origin='left1A1',destination='C1right1',vehicle_count=10,end=60),'through',session_id=self.sid)
        await self.manager._tasks[demand['id']]
        did = demand['network_id']
        self.start('traffic_edit',dict(demand_id=did,traffic_edit_operation='reroute',road_name='A1B1',percentage=50))
        partial = dict(failed_count=2,matched_count=10,feasible_count=3,attempted_count=5,text='仅有3辆可绕行')
        with patch('backend.task.action.sumo.demand.preview_edit', return_value=partial):
            msg=(await self.turn('车流 '+did+' 途经 A1B1 的车辆绕行 50%'))[-1]
        self.assertIn('可行上限',msg.text)
        self.assertFalse(self.state.active_task.confirmed_fingerprint)
        msg=(await self.turn('按可行上限'))[-1]
        self.assertIn('请确认车流修改参数',msg.text)
        self.assertEqual(30,self.state.active_task.payload['percentage'])
        self.assertFalse(self.state.active_task.confirmed_fingerprint)

    async def test_agent_missing_evidence(self):
        from test_task_agent import decision
        self.agent_start('traffic_query',dict(traffic_query_action='vehicle_total'),{
            'AgentDecision':[decision('analyze','vehicle_types')],
            'Analysis':[dict(conclusion='共10辆车。',evidence=['vehicle_total','vehicle_types'])],
            'Review':[dict(verdict='supported',gap=None,evidence=['vehicle_total','od_distribution'])]})
        msg=await self.turn('车流 '+self.did+' 联合分析车辆总数和OD')
        self.assertIn('证据不足',msg[-1].text)
        self.assertIsNone(self.state.active_task)

    async def test_agent_dual_choice(self):
        from test_task_agent import decision
        llm=self.agent_start('traffic_edit',dict(road_name='A0A1',factor=0.5),{'AgentDecision':[decision('query','edge_usage'),decision('finish')]})
        msg=await self.turn('让车流 '+self.did+' 途经 A0A1 的车辆减少一半')
        self.assertIn('保留全网车辆总数',msg[-1].text)
        self.assertFalse(llm.role_responses['AgentDecision'])
        self.assertTrue(any('10' in x.text for x in msg[:-1]),str(msg))
        await self.turn('1')
        self.assertEqual('scale_local',self.state.active_task.payload['operation'])
        self.assertFalse(self.state.active_task.confirmed_fingerprint)

    async def test_agent_compound(self):
        from test_task_agent import decision
        refs=['vehicle_total','vehicle_types','od_distribution']
        llm=self.agent_start('traffic_query',dict(traffic_query_action='vehicle_total'),{
            'AgentDecision':[decision('analyze','vehicle_types'),decision('analyze','od_distribution')],
            'Review':[dict(verdict='replan',gap='仍需OD',evidence=refs[:2]),dict(verdict='supported',gap=None,evidence=refs)],
            'Analysis':[dict(conclusion='尚缺OD',evidence=refs[:2]),dict(conclusion='共10辆车，均为乘用车。',evidence=refs)]})
        msg=await self.turn('请联合分析车流 '+self.did+' 的总数、车型分布和OD分布')
        self.assertIn('综合分析',msg[-1].text,str([x.text for x in msg]))
        self.assertFalse(any(llm.role_responses.values()))
        self.assertGreaterEqual(sum(bool(x.chart) for x in msg),2)
        self.assertIsNone(self.state.active_task)

    async def test_agent_bound_network_and_demand(self):
        from test_task_agent import decision
        refs = ['vehicle_total', 'summary']
        self.agent_start('traffic_query', dict(traffic_query_action='vehicle_total'), {
            'AgentDecision': [decision('analyze', 'summary')],
            'Analysis': [dict(conclusion='路网含48条道路，计划车辆共10辆。', evidence=refs)],
            'Review': [dict(verdict='supported', gap=None, evidence=refs)]})
        msg = await self.turn('综合分析车流 ' + self.did + ' 的总数及其源路网概况')
        self.assertTrue(any('路网概况：道路 48 条' in m.text for m in msg))
        self.assertIn('综合分析', msg[-1].text)
        self.assertIsNone(self.state.active_task)

    async def test_agent_failed_dependency(self):
        from unittest.mock import patch
        from test_task_agent import decision
        plan = decision('analyze', 'vehicle_types', 'od_distribution')
        plan['steps'][1]['depends_on'] = ['vehicle_types']
        self.agent_start('traffic_query', dict(traffic_query_action='vehicle_total'),
                         {'AgentDecision': [plan]})
        with patch('backend.plan.agent.execute', side_effect=TimeoutError()) as execute:
            msg = await self.turn('联合分析车流 ' + self.did + ' 的车辆总数、车型与OD')
        execute.assert_awaited_once()
        self.assertTrue(any('车辆总数：10 辆' in m.text for m in msg))
        self.assertIn('证据不足', msg[-1].text)
        self.assertIsNone(self.state.active_task)

    async def test_agent_ask(self):
        from test_task_agent import decision
        self.agent_start('traffic_edit',dict(traffic_edit_operation='adjust_od',direction='increase'),
                         {'AgentDecision':[decision('ask_user',slot='vehicle_class')]})
        await self.turn('车流 '+self.did+' 添加指定OD的车')
        self.state.interrupted_active_task()
        self.state = DialogueState.from_dict(self.state.to_dict())
        self.assertTrue(self.state.resumed_active_task('traffic_edit'))
        self.assertIn('添加指定OD的车', self.state.active_task.objective)
        self.assertEqual('vehicle_class',self.state.active_task.interaction.get('slot'))
        self.assertFalse(self.state.active_task.confirmed_fingerprint)

    async def test_add_vehicles_with_explicit_od_never_discards_route(self):
        self.start('traffic_edit',dict(demand_id=self.did,traffic_edit_operation='adjust_vehicles',direction='increase',
                                      vehicle_count=3,vehicle_class='bus',origin='A0A1',destination='A1A2',begin=900,end=1800))
        await self.turn('车流 ' + self.did + '，追加3辆从A0A1到A1A2的公交车，900到1800秒')
        payload=self.state.active_task.payload
        self.assertEqual(('adjust_od','A0A1','A1A2',900,1800),
                         tuple(payload[k] for k in ('operation','origin','destination','begin','end')))

    async def test_od_edit_menu_requires_window_and_class_and_matches_direct(self):
        self.start('traffic_edit',dict(demand_id=self.did), dict(origin='A0A1',destination='A1A2'),
                   dict(vehicle_count=200), dict(begin=600), dict(end=1800), dict(vehicle_class='bus'))
        menu = (await self.turn('修改车流 '+self.did))[-1].text
        self.assertIn('增减指定 OD',menu)
        self.assertIn('减少', (await self.turn('2'))[-1].text)
        await self.turn('增加')
        await self.turn('A0A1到A1A2')
        for reply, slot in [('200辆','begin'),('600秒','end'),('1800秒','vehicle_class')]:
            await self.turn(reply)
            self.assertEqual(slot,self.state.active_task.interaction.get('slot'))
            self.assertFalse(self.state.active_task.confirmed_fingerprint)
        msg=(await self.turn('公交车'))[-1]
        self.assertIn('条件泊松',msg.text)
        payload=self.state.active_task.payload.copy()
        await self.turn('取消')
        self.start('traffic_edit',dict(demand_id=self.did,traffic_edit_operation='adjust_od',
                   direction='increase',vehicle_count=200,origin='A0A1',destination='A1A2',
                   begin=600,end=1800,vehicle_class='bus'))
        await self.turn('车流 '+self.did+' 从A0A1到A1A2，600到1800秒增加200辆公交车')
        self.assertEqual(payload,self.state.active_task.payload)

    async def test_increase_prompt_requests_count_and_class_together(self):
        self.start('traffic_edit',dict(demand_id=self.did),dict(vehicle_count=10,vehicle_class='bus'))
        await self.turn('修改车流 '+self.did)
        await self.turn('增减车辆')
        prompt=(await self.turn('增加车辆'))[-1]
        self.assertEqual('请提供要增加的车辆数量（正整数）和车型，比如：10 辆公交车。',prompt.text)
        await self.turn('10 辆公交车')
        self.assertEqual('confirm',self.state.active_task.step_id)
        self.assertEqual('bus',self.state.active_task.payload['vehicle_class'])
        self.assertEqual(10,self.state.active_task.payload['count'])

    async def test_adjust_menu_accepts_count_correction_after_shortage(self):
        self.start('traffic_edit',dict(demand_id=self.did),dict(vehicle_count=11),dict(vehicle_count=2))
        await self.turn('修改车流 '+self.did)
        await self.turn('增减车辆')
        await self.turn('减少车辆')
        msg=(await self.turn('11辆'))[-1]
        self.assertIn('10 辆', msg.text)
        self.assertEqual('vehicle_count',self.state.active_task.interaction.get('slot'))
        await self.turn('2辆')
        self.assertEqual('decrease',self.state.active_task.payload['direction'])
        self.assertEqual(2,self.state.active_task.payload['count'])

    async def test_source_check_has_no_operation_and_text_choice_works(self):
        from unittest.mock import patch
        from backend.infrastructure.sumo.demand_skills import checked_catalog
        from backend.skill_runtime.demand_models import DemandSources

        for flow in ('traffic_query', 'traffic_edit'):
            self.start(flow, dict(demand_id=self.did))
            with patch('backend.task.action.sumo.demand.checked_catalog', wraps=checked_catalog) as check:
                prompt = (await self.turn(('查询车流 ' if flow == 'traffic_query' else '修改车流 ') + self.did))[-1]
                check.assert_awaited_once()
                self.assertIs(type(check.await_args.args[0]), DemandSources)
                self.assertIsNone(prompt.chart)
            if flow == 'traffic_query':
                answer = (await self.turn('车辆总数'))[-1]
                self.assertIn('车辆总数：10 辆', answer.text)
                self.assertEqual('heatmap', answer.chart['kind'])
                self.assertIsNone(self.state.active_task)
            else:
                self.assertIn('请选择车流修改操作', prompt.text)
        self.assertEqual(self.before, self.source.read_bytes())

    async def test_query_finishes_without_reopening_detector_until_explicit_resume(self):
        from test_output_guidance import Planner as Turns
        self.dialogue = build_dialogue_engine(job_manager=self.manager, planner=Turns([
            ('traffic_generation',dict(network_id=self.net, method='detector')),
            ('traffic_query',dict(demand_id=self.did)),
            ('traffic_query',dict(traffic_query_action='vehicle_types')),
        ]))
        ask = (await self.turn('按道路检测器生成车流 '+self.net))[-1]
        self.assertEqual('counts', ask.upload['role'])
        original = self.state.active_task.task_id
        await self.turn('车流 ' + self.did + '，我想查询车流')
        answer = await self.turn('1')
        self.assertEqual('heatmap',answer[-1].chart['kind'])
        self.assertFalse(any(m.upload or '继续刚才' in m.text for m in answer))
        self.assertIsNone(self.state.active_task)
        self.state = DialogueState.from_dict(self.state.to_dict())
        again = await self.turn('继续查询车型分布')
        self.assertEqual('donut',again[-1].chart['kind'])
        self.assertIsNone(self.state.active_task)
        self.assertEqual([original],[task.task_id for task in self.state.paused_tasks])
        resumed = await self.turn('继续车流生成')
        self.assertEqual('counts',resumed[-1].upload['role'])
        self.assertNotEqual(ask.upload['task_id'],resumed[-1].upload['task_id'])
        self.assertEqual(original,self.state.active_task.task_id)
        self.assertEqual(self.net,self.state.active_task.slots['network_id'])

    async def test_paused_query_waits_for_generated_demand(self):
        from test_output_guidance import Planner as Turns
        self.dialogue=build_dialogue_engine(job_manager=self.manager,planner=Turns([
            ('traffic_query', dict(traffic_query_action='vehicle_total')),
            ('traffic_generation',dict(network_id=self.net,method='od_pair',origin='A0A1',
                                       destination='A1A2',vehicle_count=3,end=60))]))
        self.assertTrue((await self.turn('查询车流'))[-1].upload)
        await self.turn('先生成车流 '+self.net)
        result=await self.turn('确认')
        job=next(m.object.id for m in result if m.object and m.object.type=='job')
        await self.manager._tasks[job]
        self.assertEqual(dict(job_id=job,role='source_demand',resource_type='demand'),
                         self.state.active_task.waiting_job)

    async def test_query_then_edit_reuses_pair_preserves_original(self):
        self.start('traffic_query',dict(demand_id=self.did))
        messages=await self.turn('车流 ' + self.did + '，查询车流')
        self.assertEqual(7,len(self.state.active_task.interaction['items']))
        self.assertIn('1、车辆总数\n',messages[-1].text)
        self.assertNotIn('车流基本信息', messages[-1].text)
        messages=await self.turn('2')
        self.assertTrue(messages[-1].chart)
        self.assertIsNone(self.state.active_task)
        self.start('traffic_edit',dict(traffic_edit_operation='scale_global',factor=1.3),dict(factor=1.2))
        self.assertIn('13',(await self.turn('将这份车流增加30%'))[-1].text)
        self.assertIn('12',(await self.turn('改为增加20%'))[-1].text)
        self.assertEqual(1,len(await self.manager.list_traffic('alice',self.sid)))
        result=await self.turn('确认')
        job=next(m.object.id for m in result if m.object and m.object.type=='job')
        await self.manager._tasks[job]
        data=await self.manager.get_job('alice',job,self.sid)
        self.assertEqual('SUCCESS',data['status'],data.get('error'))
        self.assertIn('车流已修改',data['notification'])
        target=await self.manager.artifact('alice',data['network_id'],'routes',session_id=self.sid)
        self.assertEqual(12,len(ET.parse(target).findall('vehicle')))
        self.assertEqual(self.before,self.source.read_bytes())
        self.assertFalse(await self.manager.artifact('alice',data['network_id'],'routes',session_id='another'))
        self.start('traffic_query',dict(demand_id=data['network_id'],traffic_query_action='vehicle_total'))
        query=(await self.turn('查询修改后的车流 '+data['network_id']))[-1]
        self.assertEqual('heatmap',query.chart['kind'])
        self.assertIn('12 辆',query.text)

    async def test_all_query_charts_and_edit_job_publication(self):
        for action, extras in [
            ('vehicle_total',{}), ('vehicle_types',{}), ('time_distribution',{'interval':15}),
            ('od_distribution',{}), ('edge_usage',{'road_name':'A0A1'}),
            ('vehicle_route',{'vehicle_id':ET.parse(self.source).find('vehicle').get('id')}),
            ('turn_ratio',{'junction_id':'A1','approach':'A0A1'}),
        ]:
            with self.subTest(query=action):
                self.start('traffic_query',dict(demand_id=self.did,traffic_query_action=action,**extras))
                message=(await self.turn('车流 ' + self.did + '，查询计划车流'))[-1]
                self.assertTrue(message.chart,message.text)
                self.assertIsNone(self.state.active_task)
        for action, extras, n in [
            ('adjust_vehicles',dict(direction='increase',vehicle_count=2),12),
            ('adjust_vehicles',dict(direction='decrease',vehicle_count=2),8),
            ('adjust_od',dict(direction='decrease',vehicle_class='all',vehicle_count=2,origin='A0A1',destination='A1A2',begin=0,end=60),8),
            ('adjust_od',dict(direction='increase',vehicle_class='bus',vehicle_count=2,origin='A0A1',destination='A1A2',begin=900,end=1800),12),
            ('scale_local',dict(road_name='A0A1',factor=0.8),8),
            ('redistribute_vehicle_mix',dict(vehicle_mix=[dict(vehicle_class=k,percentage=v) for k,v in
                                               [('passenger',70),('truck',20),('bus',10)]]),10),
        ]:
            with self.subTest(edit=action):
                self.start('traffic_edit',dict(demand_id=self.did,traffic_edit_operation=action,**extras))
                question=(await self.turn('车流 ' + self.did + '，修改车流'))[-1]
                self.assertIn('确认车流修改参数', question.text)
                job=(await self.turn('确认'))[-1].object.id
                await self.manager._tasks[job]
                data=await self.manager.get_job('alice',job,self.sid)
                self.assertEqual('SUCCESS', data['status'],data['error'])
                file=await self.manager.artifact('alice',data['network_id'],'routes',session_id=self.sid)
                self.assertEqual(n,len(ET.parse(file).findall('vehicle')))
                item = await self.manager.get_network('alice',data['network_id'],session_id=self.sid)
                departures = [float(v.get('depart')) for v in ET.parse(file).findall('vehicle')]
                self.assertEqual((min(departures),max(departures)),
                                 (item['metadata']['begin'],item['metadata']['end']))
                if action=='redistribute_vehicle_mix':
                    self.assertEqual({'passenger':7,'truck':2,'bus':1},data['chart']['after_mix'])
        self.assertEqual(self.before,self.source.read_bytes())

    async def test_route_preview_is_bound_to_confirmation_and_verified_output(self):
        from backend.model.dialogue_state_record import DialogueStateRecord
        from backend.repository.dialogue_state_repository import DialogueStateRepository
        from backend.simulation.resources import JobConflictError, owner_key
        from backend.api.router.netedit import route_selections
        for direction in ('increase','decrease'):
            self.start('traffic_edit',dict(demand_id=self.did,traffic_edit_operation='adjust_od',
                direction=direction,vehicle_class='passenger',vehicle_count=2,origin='A0A1',
                destination='A1A2',begin=0,end=60))
            msg = (await self.turn('车流 ' + self.did + '，修改车流'))[-1]
            self.assertIsNotNone(msg.visualization, msg.text)
            body = {k:v for k,v in msg.visualization.items() if k not in ('title','network_id','stage')}
            async with self.manager.session_factory() as db:
                await DialogueStateRepository(db).save(self.state)
                # The repository uses a Core upsert, outside JobCase's ORM insert tracker.
                self.created_rows.add((DialogueStateRecord,owner_key('alice')))
            plan = await self.manager.visualize_network('alice',self.net,body,self.sid)
            self.assertEqual(route_selections(plan,0),[{'A0A1','A1A2'}])
            with self.assertRaises(JobConflictError):
                await self.manager.visualize_network('alice',self.net,dict(body,plan_fingerprint='0'*64),self.sid)
            job = (await self.turn('确认'))[-1].object.id
            await self.manager._tasks[job]
            data = await self.manager.get_job('alice',job,self.sid)
            self.assertEqual(data['status'],'SUCCESS', data['error'])
            actual = dict(operation='traffic_routes',demand_id=data['network_id'])
            view = await self.manager.visualize_network('alice',self.net,actual,self.sid)
            self.assertEqual(view['route_view'],plan['route_view'])
            group = view['route_view']['groups'][0]
            self.assertEqual(group['count'],2)
            self.assertEqual(group['after' if direction=='increase' else 'before'],['A0A1','A1A2'])
            with self.assertRaises(LookupError):
                await self.manager.visualize_network('alice',self.net,actual,'other')
            file = await self.manager.artifact('alice',data['network_id'],'routes',session_id=self.sid)
            file.write_bytes(file.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                await self.manager.visualize_network('alice',self.net,actual,self.sid)

    async def test_reroute_both_native_views_are_bound_to_the_verified_routes(self):
        from unittest.mock import patch
        from backend.api.router import netedit
        from backend.model.dialogue_state_record import DialogueStateRecord
        from backend.repository.dialogue_state_repository import DialogueStateRepository
        from backend.simulation.resources import owner_key
        from backend.skill_runtime.visualization_models import VisualizationRequest

        demand = await self.manager.submit_traffic('alice', dict(method='od_pair', network_id=self.net,
            origin='left1A1',destination='C1right1',vehicle_count=10,end=60),'through',session_id=self.sid)
        await self.manager._tasks[demand['id']]
        did = demand['network_id']
        self.start('traffic_edit',dict(demand_id=did,traffic_edit_operation='reroute',road_name='A1B1',percentage=50))
        msg = (await self.turn('车流 '+did+' 途经 A1B1 的车辆绕行 50%'))[-1]
        self.assertIsNotNone(msg.visualization,msg.text)
        async with self.manager.session_factory() as db:
            await DialogueStateRepository(db).save(self.state)
            self.created_rows.add((DialogueStateRecord,owner_key('alice')))
        opts = {k:v for k,v in msg.visualization.items() if k in VisualizationRequest.model_fields}
        plan = await self.manager.visualize_network('alice',self.net,opts,self.sid)
        self.assertEqual(plan['route_view']['changed_count'],5)
        job = (await self.turn('确认'))[-1].object.id
        await self.manager._tasks[job]
        output = await self.manager.get_job('alice',job,self.sid)
        self.assertEqual(output['status'],'SUCCESS',output['error'])
        body = VisualizationRequest(operation='traffic_routes',demand_id=output['network_id'],
                                    expected_source_sha256=output['parameters']['source_sha256'])
        with patch.object(netedit,'NativeView') as native:
            result = await netedit.open_view(self.net,body,self.sid,user_id='alice',manager=self.manager)
            try:
                self.assertEqual(result['count'],2)
                original, changed = [c.args for c in native.call_args_list]
                self.assertEqual(original[3],changed[3])
                self.assertIn('edge:A1B1',original[2])
                self.assertNotIn('edge:A1B1',changed[2])
                self.assertEqual([set(s[5:] for s in row[2]) for row in [original,changed]],
                                 netedit.route_selections(plan,0))
            finally:
                await netedit.update(netedit.Navigation(token=result['token'],close=True),self.sid,user_id='alice')

    async def test_contextual_reference_reuses_selected_resource(self):
        from backend.domain.messages import FocusedObject
        self.state.set_focused_object(FocusedObject(type='demand',id=self.did,title='测试车流'))
        self.start('traffic_query',dict(traffic_query_action='vehicle_types',demand_reference='这份车流'))
        result=await self.turn('这份车流中，小汽车和货车分别占多少？')
        self.assertEqual('donut', result[-1].chart['kind'])
        self.start('traffic_query',dict(traffic_query_action='vehicle_total',demand_reference='unknown.rou.xml'))
        result=await self.turn('查看 unknown.rou.xml 的车辆数')
        self.assertIsNone(result[-1].chart)
        self.assertIn('找不到', result[-1].text)

    async def test_replaced_generation_does_not_reuse_resource_id(self):
        self.source.write_bytes(self.before+b'\n')
        self.start('traffic_query',dict(demand_id=self.did,traffic_query_action='vehicle_total'))
        result=await self.turn('车流 ' + self.did + '，查看基本信息')
        self.assertTrue(result[-1].upload)
        self.assertIsNone(result[-1].chart)
        self.assertIn('已变化',result[-1].text)

    async def test_file_change_prevents_confirmed_submission(self):
        self.start('traffic_edit',dict(demand_id=self.did,traffic_edit_operation='adjust_vehicles',direction='increase',vehicle_count=3))
        await self.turn('车流 ' + self.did + '，再加3辆')
        self.assertEqual('confirm',self.state.active_task.step_id)
        self.source.write_bytes(self.before+b'\n')
        await self.turn('确认')
        self.assertEqual(2,len(await self.manager.list_jobs('alice',self.sid)))
        self.assertFalse(self.state.active_task.confirmed_fingerprint)
