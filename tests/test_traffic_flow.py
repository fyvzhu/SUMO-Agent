"""All seven methods: full inputs and collect-then-complete against native Skills."""
import json,unittest
from pathlib import Path
from uuid import uuid4
from backend.domain.messages import UserMessage,MessageType,FocusedObject
from backend.domain.state import DialogueState
from backend.engine.builder import build_dialogue_engine
from backend.infrastructure.sumo.network_query import NetworkCatalog
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
from backend.uploads.store import UploadStore
from test_network_operations_flow import Planner
import test_traffic_skills as traffic_fixtures

class Manager:
    def __init__(self,test):
        self.test=test;self.calls=[];self.upload_store=UploadStore(test.root/'uploads')
    async def list_networks(self,owner,session_id=None):return [{'id':'source','filename':'simplified_network_test.net.xml','parameters':{'network_type':'simplified'}}]
    async def matching_networks(self,owner,reference,session_id=None):return await self.list_networks(owner,session_id) if reference in {'source','simplified_network_test.net.xml'} else []
    async def get_network(self,owner_id,network_id,session_id=None):return (await self.list_networks(owner_id,session_id))[0] if network_id=='source' else None
    async def source_catalog(self,owner,id_):return NetworkCatalog(self.test.source)
    async def query_network(self,owner,id_,parameters,session_id=None):
        result=await self.test.runtime.invoke('network-query-skill',{**parameters,'source_file':str(self.test.source)})
        return result.metadata['result']
    async def traffic_input_files(self,owner,inputs,sid):return {role:str(self.upload_store.input_path(owner,id_,sid)) for role,id_ in inputs.items()}
    async def submit_traffic(self,owner,parameters,request_id,session_id=None):
        self.calls.append(parameters)
        result=await self.test.runtime.invoke(TRAFFIC_SKILLS[parameters['method']],{**parameters,'source_file':str(self.test.source),
            'input_files':await self.traffic_input_files(owner,parameters.get('inputs',{}),session_id)},self.test.root/('job-'+uuid4().hex))
        self.test.assertTrue(result.metadata['validated'])
        return {'id':uuid4().hex,'network_id':uuid4().hex,'status':'SUCCESS'}

class TrafficFlowTests(unittest.IsolatedAsyncioTestCase):
    csv=traffic_fixtures.TrafficSkillTests.csv;params=traffic_fixtures.TrafficSkillTests.params
    async def asyncSetUp(self):await traffic_fixtures.TrafficSkillTests.asyncSetUp(self)
    async def turn(self,engine,state,text=None,obj=None):
        return await engine.handle_dialogue(state,UserMessage(state.user_id,uuid4().hex,MessageType.TEXT if text else MessageType.OBJECT,text=text,object=obj))

    async def test_od_collects_endpoints_then_rate_and_confirms_without_levels(self):
        state = DialogueState('owner')
        state.new_session()
        manager = Manager(self)
        engine = build_dialogue_engine(job_manager=manager, planner=Planner('traffic_generation', [
            dict(network_id='source',method='od_pair'), dict(origin=self.a),dict(destination=self.b),
            dict(traffic_level='heavy'),dict(vehicle_count=3,rate_vph=60),
            dict(rate_vph=60,end=180,via_edge_ids=[self.route[1].getID()])]))
        for answer, prompt in [('指定起终点 路网 source','起点道路'),(self.a,'终点道路'),(self.b,'车辆总数'),
                               ('重度','小时流率'),('3辆，每小时60辆','二选一')]:
            text = (await self.turn(engine,state,answer)).messages[-1].text
            self.assertIn(prompt,text)
            self.assertNotIn('请选择车流程度',text)
        text = (await self.turn(engine,state,'每小时60辆，持续180秒')).messages[-1].text
        for item in ('起点：'+self.a,'终点：'+self.b,'途经道路：'+self.route[1].getID(),
                     '小时流率：60 辆/小时','0–180 秒'):
            self.assertIn(item,text)
        self.assertFalse(manager.calls)
        await self.turn(engine,state,'确认')
        self.assertEqual(60,manager.calls[0]['rate_vph'])
        self.assertNotIn('traffic_level',manager.calls[0])
        self.assertNotIn('vehicle_count',manager.calls[0])

    async def test_od_switch_and_short_answers(self):
        for answer, expected in [('3','车辆总数：3 辆'),('3辆','车辆总数：3 辆'),
                                 ('每小时600辆','小时流率：600 辆/小时'),('600辆/小时','小时流率：600 辆/小时')]:
            with self.subTest(answer=answer):
                state = DialogueState('owner')
                state.new_session()
                manager = Manager(self)
                engine = build_dialogue_engine(job_manager=manager, planner=Planner('traffic_generation', [
                    dict(method='random',network_id='source',traffic_level='light'),
                    dict(method='od_pair',origin=self.a,destination=self.b)]))
                await self.turn(engine,state,'生成轻度随机车流 路网 source')
                text = (await self.turn(engine,state,'换成指定起终点')).messages[-1].text
                self.assertIn('二选一',text)
                text = (await self.turn(engine,state,answer)).messages[-1].text
                self.assertIn(expected,text)
                self.assertNotIn('traffic_level',state.active_task.payload)
                self.assertFalse(manager.calls)

    async def test_legacy_od_confirmation_is_refreshed(self):
        state = DialogueState('owner')
        state.new_session()
        manager=Manager(self)
        engine=build_dialogue_engine(job_manager=manager,planner=Planner('traffic_generation',[
            dict(network_id='source',method='od_pair',origin=self.a,destination=self.b,vehicle_count=4)]))
        await self.turn(engine,state,'指定起终点4辆 路网 source')
        task=state.active_task
        task.payload['arrival_process']='poisson'
        from backend.task.flow.confirmation import fingerprint
        task.summary_fingerprint=fingerprint(task)
        reply=await self.turn(engine,state,'确认')
        self.assertIn('车辆总数：4 辆',reply.messages[-1].text)
        self.assertFalse(manager.calls)
        self.assertNotIn('arrival_process',state.active_task.payload)

    async def test_random_menu_level_and_confirmation(self):
        state = DialogueState('owner')
        state.new_session()
        engine = build_dialogue_engine(job_manager=Manager(self),
            planner=Planner('traffic_generation', [{'network_id': 'source'}]))
        menu = (await self.turn(engine, state, '我想生成车流 路网 source')).messages[-1].text
        self.assertIn('1、随机车流\n2、指定起终点', menu)
        prompt = (await self.turn(engine, state, '随机车流')).messages[-1].text
        self.assertEqual('请选择车流程度：\n1、轻\n2、中\n3、重', prompt)
        result = (await self.turn(engine, state, '中度')).messages[-1].text
        self.assertIn('请确认车流生成参数：\n路网：simplified_network_test.net.xml\n方式：随机车流\n'
                      '时段：0–3600 秒\n程度：中\n发车方式：泊松发车，实际数量会围绕预期数量波动。', result)
        self.assertIn('输出目录：', result)
        self.assertNotIn('passenger', result)
        self.assertEqual('passenger', state.active_task.payload['vehicle_class'])
        self.assertEqual('medium', state.active_task.payload['traffic_level'])

    async def test_random_departure_text_tracks_actual_parameters(self):
        for options, quantity, departure in [
            (dict(vehicle_count=30), '预计车辆数：30 辆', '泊松发车'),
            (dict(rate_vph=600), '小时流率：600 辆/小时', '泊松发车'),
            (dict(traffic_level='heavy'), '程度：重', '泊松发车'),
        ]:
            with self.subTest(options=options):
                state = DialogueState('owner')
                state.new_session()
                params = dict(method='random', network_id='source', vehicle_class='truck', **options)
                engine = build_dialogue_engine(job_manager=Manager(self), planner=Planner('traffic_generation', [params]))
                text = (await self.turn(engine, state, '生成随机车流 路网 source')).messages[-1].text
                self.assertIn('车型：货车', text)
                self.assertIn(quantity, text)
                self.assertIn('发车方式：' + departure, text)
                self.assertNotIn('固定车辆总数', text)

    async def test_output_directory_shown_and_submitted_after_confirmation(self):
        from unittest.mock import AsyncMock
        for chosen in (None,str((self.root/'chosen-traffic').resolve())):
            manager=Manager(self);state=DialogueState('owner');state.new_session()
            updates={'method':'random','network_id':'source','vehicle_count':3,'end':60}
            if chosen:updates['output_dir']=chosen
            manager.submit_traffic=AsyncMock(return_value={'id':'job','network_id':'traffic','status':'PENDING'})
            engine=build_dialogue_engine(job_manager=manager,planner=Planner('traffic_generation',[updates]))
            result=await self.turn(engine,state,'生成车流 路网 source')
            expected=chosen or f'自动创建 outputs/用户标识/{state.current_session().output_folder}/output_时间后缀/'
            self.assertIn('输出目录：'+expected,'\n'.join(m.text or '' for m in result.messages))
            self.assertFalse(manager.submit_traffic.called)
            await self.turn(engine,state,'确认')
            self.assertEqual(chosen,manager.submit_traffic.call_args.args[1].get('output_dir'))
    async def test_gps_directory_change_keeps_summary_and_requires_new_confirmation(self):
        state = DialogueState('owner')
        state.new_session()
        manager = Manager(self)
        source = Path(self.params('gps')['input_files']['gps'])
        upload = manager.upload_store.create_input('owner',state.current_session_id,'t','gps',
                                                   source.read_bytes(),source.name)
        chosen = str((self.root/'gps-output').resolve())
        engine = build_dialogue_engine(job_manager=manager, planner=Planner('traffic_generation', [
            dict(method='gps', network_id='source', inputs={'gps':upload['id']}, crs='local_xy', end=60),
            dict(output_dir=chosen)]))
        initial = (await self.turn(engine,state,'根据轨迹生成车流 source '+upload['id'])).messages[-1].text
        updated = (await self.turn(engine,state,'请输出到'+chosen)).messages[-1].text
        self.assertIn('输入：GPS 车辆轨迹文件\n输出目录：自动创建',initial)
        self.assertEqual(initial.split('输出目录：')[0],updated.split('输出目录：')[0])
        self.assertEqual(1, updated.count('输出目录：'+chosen))
        self.assertNotIn('如需指定输出目录',updated)
        self.assertFalse(manager.calls)
        await self.turn(engine,state,'确认')
        self.assertEqual([chosen],[job['output_dir'] for job in manager.calls])

    async def test_seven_complete_and_seven_clarified_methods(self):
        for method in TRAFFIC_SKILLS:
            for partial in (False,True):
                with self.subTest(method=method,partial=partial):
                    state=DialogueState('owner');state.new_session();manager=Manager(self);data=self.params(method)
                    data.pop('source_file');data.pop('source_sha256');files=data.pop('input_files',{})
                    inputs={}
                    for role,path in files.items():
                        record=manager.upload_store.create_input('owner',state.current_session_id,'t',role,Path(path).read_bytes(),Path(path).name)
                        inputs[role]=record['id']
                    data.update(network_id='source',inputs=inputs)
                    if method=='taz_od':data.pop('crs',None) # Edge-based TAZ XML does not require a geographic projection.
                    withheld={}
                    if partial:
                        if inputs:
                            role='counts' if method=='detector' else next(reversed(inputs));withheld={'inputs':{role:inputs.pop(role)}}
                        else:
                            key='vehicle_count' if method=='random' else 'destination';withheld[key]=data.pop(key)
                    engine=build_dialogue_engine(job_manager=manager,planner=Planner('traffic_generation',[data,withheld] if partial else [data]))
                    first=await self.turn(engine,state,'生成车流 source '+str(inputs))
                    if partial:
                        self.assertEqual('collect',state.active_task.step_id)
                        self.assertFalse(manager.calls)
                        first=await self.turn(engine,state,'补充参数 '+str(withheld))
                    summary = '\n'.join(m.text or '' for m in first.messages)
                    for field in ('请确认车流生成参数：', '路网：', '方式：', '时段：', '输出目录：',
                                  '如需指定输出目录', '回复“确认”后提交任务'):
                        self.assertEqual(1, sum(line.startswith(field) for line in summary.splitlines()), summary)
                    self.assertNotIn('车型：passenger', summary)
                    self.assertNotIn('按输入数据的记录和计数', summary)
                    self.assertFalse(manager.calls)
                    await self.turn(engine,state,'确认');self.assertEqual(1,len(manager.calls));self.assertIsNone(state.active_task)

    async def test_three_distinct_interrupt_and_resume_pairs_preserve_old_parameters(self):
        from backend.plan.turn_plan import TurnPlan
        class QueuePlanner:
            def __init__(self,items):self.items=list(items)
            async def predict(self,state,**kwargs):return TurnPlan.from_dict({'task':{'commands':self.items.pop(0)},'chitchat':None})
        cases=[('real_network_generation',{'network_type':'simplified','nx':3},'traffic_generation',{'method':'random','network_id':'source','vehicle_count':3,'end':60},'nx',3),
            ('network_edit',{'network_id':'source','edit_operation':'set_speed','edge_ids':[self.a]},'traffic_generation',{'method':'random','network_id':'source','vehicle_count':3,'end':60},'edge_ids',[self.a]),
            ('traffic_generation',{'method':'od_pair','network_id':'source','origin':self.a,'vehicle_count':3},'network_query',{'network_id':'source','query_action':'summary'},'origin',self.a)]
        for old,old_updates,new,new_updates,key,value in cases:
            with self.subTest(old=old,new=new):
                manager=Manager(self);state=DialogueState('owner')
                planner=QueuePlanner([[{'command':'start_flow','flow':old},{'command':'set_slots','slots':old_updates}],
                    [{'command':'start_flow','flow':new},{'command':'set_slots','slots':new_updates}]])
                engine=build_dialogue_engine(job_manager=manager,planner=planner)
                await self.turn(engine,state,'开始原任务 路网 source');original_id=state.active_task.task_id
                response=await self.turn(engine,state,'先处理另一个任务 路网 source')
                if new=='traffic_generation':
                    self.assertEqual(original_id,state.paused_tasks[-1].task_id)
                    self.assertEqual(value,state.paused_tasks[-1].slots[key])
                    response=await self.turn(engine,state,'确认')
                self.assertEqual(old,state.active_task.flow_id);self.assertEqual(value,state.active_task.slots[key])
                self.assertEqual(original_id,state.active_task.task_id);self.assertFalse(state.paused_tasks)
                self.assertIn('继续','\n'.join(m.text or '' for m in response.messages))

    async def test_idle_timeout_clears_traffic_context_and_paused_tasks(self):
        import time
        from backend.plan.turn_plan import TurnPlan
        class QueuePlanner:
            async def predict(self,state,**kwargs):
                return TurnPlan.from_dict({'task':{'commands':[{'command':'start_flow','flow':'network_query'},
                    {'command':'set_slots','slots':{'network_id':'source','query_action':'summary'}}]},'chitchat':None})
        manager=Manager(self);state=DialogueState('owner');sid=state.new_session().session_id
        from backend.domain.contexts import TaskContext
        state.active_task=TaskContext('traffic_generation','collect',slots={'method':'gps','inputs':{'gps':'old'}})
        state.interrupted_active_task();state.active_task=TaskContext('traffic_generation','collect',slots={'method':'random'})
        state._snapshot_session();state.current_session().last_activity_at=time.time()-185*86400
        engine=build_dialogue_engine(job_manager=manager,planner=QueuePlanner())
        await self.turn(engine,state,'查询路网概况 路网 source')
        self.assertNotEqual(sid,state.current_session_id);self.assertFalse(state.paused_tasks);self.assertIsNone(state.active_task)



class TrafficSummaryTests(unittest.TestCase):
    def summary(self, method, **kwargs):
        from backend.task.action.sumo.traffic import generation_summary
        from backend.skill_runtime.traffic_models import TrafficRequest
        request = TrafficRequest(method=method, network_id='net', **kwargs)
        self.assertFalse(request.required_missing())
        original = request.model_dump()
        summary = generation_summary(request, 'sample.net.xml')
        self.assertEqual(original, request.model_dump())
        return summary

    def test_all_methods_share_header_and_vehicle_rules(self):
        from backend.skill_runtime.traffic_models import METHOD_LABELS
        samples = {
            'random': dict(traffic_level='medium'),
            'od_pair': dict(origin='A', destination='B', vehicle_count=5),
            'geo_od': dict(inputs={'od_data':'one'}),
            'taz_od': dict(inputs={'od_matrix':'two', 'zones':'one'}),
            'turn_ratio': dict(inputs={'turns':'two', 'inflows':'one'}),
            'detector': dict(inputs={'counts':'one'}),
            'gps': dict(inputs={'gps':'one'}),
        }
        self.assertEqual(set(samples), set(METHOD_LABELS))
        for method, options in samples.items():
            for vehicle, name in [('passenger',None), ('truck','货车'), ('bus','公交车'), ('bicycle','自行车')]:
                with self.subTest(method=method, vehicle=vehicle):
                    summary = self.summary(method, vehicle_class=vehicle, begin=15, end=120, **options)
                    header = ['请确认车流生成参数：','路网：sample.net.xml',
                              '方式：'+METHOD_LABELS[method],'时段：15–120 秒']
                    if name:
                        header.append('车型：'+name)
                    self.assertEqual(header,summary.splitlines()[:len(header)])
                    self.assertEqual(int(bool(name)),summary.count('车型：'))
                    self.assertNotIn('按输入数据的记录和计数',summary)
                    self.assertNotIn(vehicle,summary)

    def test_file_order_and_sources(self):
        for method, files, expected in [
            ('turn_ratio', ['turns','inflows'], '入口流量、转向比例文件'),
            ('detector', ['counts'], '检测器流量文件'),
            ('detector', ['route_pool','detectors','counts'], '检测器流量、检测器位置映射、候选路线文件'),
            ('geo_od', ['od_data'], '经纬度 OD 数据文件'),
            ('gps', ['gps'], 'GPS 车辆轨迹文件'),
            ('taz_od', ['od_matrix','zones'], '交通分区、分区 OD 矩阵文件'),
        ]:
            with self.subTest(method=method, files=files):
                inputs = {key:'hidden_id' for key in files}
                summary = self.summary(method, inputs=inputs)
                self.assertEqual(['输入：'+expected],summary.splitlines()[4:])
                self.assertEqual(summary,self.summary(method,inputs=dict(reversed(inputs.items()))))
        auto = self.summary('taz_od',inputs={'zones':'admin_net','od_matrix':'matrix'},scale=1.5)
        self.assertIn('分区来源：该路网自动生成的 OSM 行政分区',auto)
        self.assertIn('需求缩放系数：1.5',auto)
        self.assertTrue(auto.endswith('输入：分区 OD 矩阵文件'))
        native = self.summary('detector',inputs={'counts':'one','detectors':'two'},engine='dfrouter')
        self.assertIn('车型：按检测器数据分别生成乘用车和货车', native)
        self.assertEqual(1,native.count('车型：'))


    def test_batch_and_single_edge_od(self):
        from backend.task.action.sumo.traffic import generation_summary
        from backend.skill_runtime.traffic_models import TrafficRequest
        request = TrafficRequest(method='od_pair', network_id='net', inputs={'edge_od':'ref'}, vehicle_class='bus')
        for batch, quantity in [
            (dict(input_records=2,expected_exact_count=17),'车辆总数：17 辆'),
            (dict(input_records=2),'车辆总数或小时流率：按 CSV 各行设置'),
        ]:
            text = generation_summary(request,'net.xml',batch,edge_csv_name='edge.csv')
            self.assertIn('车型：公交车\nEdge OD：2 组',text)
            self.assertIn(quantity,text)
            self.assertTrue(text.endswith('输入文件：edge.csv'))
            self.assertNotIn('ref',text)
        text = self.summary('od_pair',origin='A',destination='D',via_edge_ids=['B','C'],rate_vph=30)
        self.assertIn('起点：A\n终点：D\n途经道路：B → C\n小时流率：30 辆/小时',text)
