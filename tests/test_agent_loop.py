import unittest
from uuid import uuid4
from unittest.mock import AsyncMock

from agent_model import SIMPLE, REAL, Model, select, reply, present
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState
from backend.agent.dialogue import DialogueEngine

GRID = dict(nx=3,ny=3,road_length_m=300,lanes=3)
CHECK = ('validate_task', {})
DEFAULT = ('set_output',dict(mode='default'))


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = Model()
        self.manager = AsyncMock()
        self.engine = DialogueEngine(self.manager, llm=self.model)
        self.state = DialogueState('alice')
        self.state.start_session()

    async def send(self, text, *calls, obj=None):
        self.model.queue.extend(calls)
        self.msg = UserMessage('alice', uuid4().hex, MessageType.OBJECT if obj else MessageType.TEXT,
                               text, obj, self.state.current_session_id)
        result = await self.engine.handle_dialogue(self.state,self.msg)
        self.assertEqual(len(result.messages),1)
        self.assertEqual(result.messages[0].text, calls[-1][1]['markdown'],
                         str([m.content for m in self.model.calls[-1][1][-2:]])[-600:])
        self.assertFalse(self.model.queue)
        self.state = DialogueState.from_dict(self.state.to_dict())
        return result.messages[0]

    async def grid(self):
        await self.send('简化路网 3x3 300米 三车道 默认目录', *select(SIMPLE),
                        ('update_task',GRID), DEFAULT, CHECK,
                        reply('**3×3**，300米，3车道，默认目录，确认？','request_confirmation'))
        self.assertEqual(self.state.active_task.status,'waiting_approval')

    async def test_confirm_then_submit_once(self):
        await self.grid()
        self.manager.submit_network.return_value = dict(job_id='j1',status='PENDING',network_id='n')
        msg = await self.send('确认',('submit_task',{}),reply('**已提交**'))
        self.assertEqual(msg.object.id,'j1')
        await self.engine.handle_dialogue(self.state,self.msg)
        self.manager.submit_network.assert_awaited_once()
        self.assertIsNone(self.state.active_task)

    async def test_execution_in_confirmation_turn_rejected_without_losing_snapshot(self):
        await self.send('简化路网 3x3 300米 三车道 默认目录', *select(SIMPLE),
                        ('update_task', GRID), CHECK, ('request_confirmation',{}),
                        ('submit_task',{}), reply('请核对网格参数'))
        self.assertEqual(self.state.active_task.status,'waiting_approval')
        self.manager.submit_network.assert_not_awaited()

    async def test_agent_cannot_silently_cancel_on_missing_inputs(self):
        await self.send('请帮我生成简化路网',*select(SIMPLE),CHECK,reply('网格大小？'))
        original = self.state.active_task.task_id
        await self.send('不要取消，先等等',('cancel_task',dict(task_id=original)),reply('保留任务。'))
        self.assertEqual(self.state.active_task.task_id, original)

    async def test_confirmation_invalidated(self):
        await self.grid()
        self.state.active_task.slots['lanes']=4
        await self.send('确认', reply('校验已过期'))
        self.assertNotIn('submit_task',self.model.calls[-1][0])
        self.manager.submit_network.assert_not_awaited()

    async def test_chitchat_and_scope(self):
        await self.send('是谁',reply(uuid4().hex[:12]))
        await self.send('地名路网',*select(REAL,'place_area'), CHECK,reply('哪儿？'))
        fields = self.model.calls[-1][0]['update_task']['properties']
        self.assertIn('location',fields)
        self.assertNotIn('bbox',fields)
        await self.send('先暂停',('suspend_task',dict(task_id=self.state.active_task.task_id)),reply('稍后继续'))
        task = self.state.paused_tasks[-1]
        await self.send('恢复',('resume_task',dict(task_id=task.task_id)),CHECK,reply('请说地名'))
        self.assertEqual(self.state.active_task.task_id,task.task_id)

    async def test_no_early_resume_even_when_the_model_attempts_it(self):
        await self.send('地名路网',*select(REAL,'place_area'), CHECK,reply('哪儿？'))
        ident = self.state.active_task.task_id
        await self.send('先暂停，查完先别恢复。', ('suspend_task',dict(task_id=ident)),
                        ('resume_task',dict(task_id=ident)), reply('原任务仍挂起。'))
        self.assertNotIn('resume_task', self.model.calls[-1][0])
        self.assertIsNone(self.state.active_task)
        self.assertEqual(self.state.paused_tasks[0].task_id, ident)
        await self.send('恢复刚才挂起的任务。', ('resume_task',dict(task_id=ident)), CHECK,reply('请说地名'))
        self.assertEqual(self.state.active_task.task_id, ident)
        self.assertFalse(self.state.paused_tasks)

    async def test_output_choice(self):
        await self.send('简化路网 3x3 300米 三车道',*select(SIMPLE),('update_task',GRID),CHECK,
                        present('保存在哪？\n1. 默认目录', '默认目录'))
        self.assertNotIn('request_confirmation', self.model.calls[-1][0])
        await self.send('1',('choose_option',dict(index=1)),CHECK,reply('请核对参数','request_confirmation'))
        self.assertEqual(self.state.active_task.output_mode,'default')

    async def test_all_open_menus_before_source_and_actual_number(self):
        from backend.agent.context_builder import operation_names
        from backend.domain.interaction import numbered_choices
        for skill, count, slot in [
            (REAL, 6, 'area_mode'), ('network-query-skill', 9, 'query_action'),
            ('network-edit-skill', 8, 'edit_operation'), ('traffic-generation-skill', 7, 'method'),
            ('traffic-query-skill', 7, 'traffic_query_action'),
            ('traffic-edit-skill', 6, 'traffic_edit_operation'),
        ]:
            with self.subTest(skill=skill):
                self.state.start_session()
                catalog = operation_names(skill)
                labels = list(reversed(catalog.values()))
                text = '\n'.join(f'{i}. **{label}**' for i, label in enumerate(labels, 1))
                await self.send('有哪些操作', *select(skill), CHECK, present(text, *labels))
                task = self.state.active_task
                self.assertEqual(task.interaction['slot'], slot)
                self.assertEqual(len(numbered_choices(task.interaction)), count)
                await self.send('1', ('choose_option', dict(index=1)), reply('继续'))
                self.assertEqual(self.state.active_task.slots[slot], list(catalog)[-1])
                self.assertFalse(numbered_choices(self.state.active_task.interaction))

    async def test_reject_mismatched_order_and_unpublished_number(self):
        from backend.domain.interaction import numbered_choices
        await self.send('真实路网', *select(REAL), CHECK,
                        present('1. 多边形范围', '交通分区范围'),
                        present('1. **多边形范围**', '多边形范围'))
        self.assertEqual(numbered_choices(self.state.active_task.interaction)[1]['updates']['area_mode'], 'polygon')
        await self.send('先解释一下', reply('这是边界范围'))
        self.assertFalse(numbered_choices(self.state.active_task.interaction))
        self.assertNotIn('choose_option', self.model.calls[-1][0])

    async def test_review_is_read_only_and_failed_draft_not_persisted(self):
        from unittest.mock import patch
        from backend.agent.verification.models import Review
        review = AsyncMock(side_effect=[Review(verdict='missing_task'), Review(verdict='accept')])
        with patch.object(self.engine.agent, '_structured', review):
            await self.send('查询路网', reply('错误草稿'), *select('network-query-skill'), CHECK,
                            present('1. 路网整体概况', '路网整体概况'))
        self.assertEqual(self.state.active_task.kind, 'network_query')
        self.assertNotIn('错误草稿', str(self.state.current_session().checkpoint))
        self.manager.submit_network.assert_not_awaited()

    async def test_review_catches_unnecessary_full_menu_for_specific_question(self):
        from unittest.mock import patch
        from backend.agent.verification.models import Review
        from backend.agent.context_builder import operation_names
        skill = 'network-query-skill'
        labels = list(operation_names(skill).values())
        menu = '\n'.join(f'{i}. **{label}**' for i, label in enumerate(labels, 1))
        review = AsyncMock(return_value=Review(verdict='wrong_operation'))
        self.manager.list_networks.return_value = []
        with patch.object(self.engine.agent, '_structured', review):
            await self.send('概况，有几条道路', *select(skill), CHECK,
                            present(menu, *labels), select(skill, 'summary')[1], CHECK,
                            reply('使用哪个路网？'))
        review.assert_awaited_once()
        self.assertEqual(self.state.active_task.slots['query_action'], 'summary')
        self.assertNotIn(menu, str(self.state.current_session().checkpoint))

    async def test_recover_public_text_without_repeating_submission(self):
        await self.grid()
        self.manager.submit_network.return_value = dict(job_id='j2',status='PENDING',network_id='n')
        internal = str(uuid4())
        await self.send('确认', ('submit_task', {}), reply(internal), reply('任务已提交'))
        self.manager.submit_network.assert_awaited_once()
        self.assertNotIn(internal, str(self.state.current_session().checkpoint))

    async def test_stalled_alternating_calls_stop_before_recursion_limit(self):
        a = ('list_files', {})
        b = ('read_file', {'file_path': f'/skills/{REAL}/SKILL.md'})
        await self.send('检查文件', b, a, b, a, reply('请补充文件用途'))
        self.assertIn('unchanged_tool_and_inputs', str(self.model.calls[-1][1]))
        self.assertNotIn('select_task', self.model.calls[-1][0])

    async def test_native_reply_and_scoped_memory(self):
        text = '**回复** ' + uuid4().hex[:12]
        await self.send('是谁', reply(text))
        await self.send('再问', reply('继续'))
        options, messages = self.model.calls[-1]
        self.assertIn(text, str(messages))
        self.assertTrue({'read_file', 'write_todos', 'inspect_file'} <= options.keys())
        self.assertFalse({'execute','task','write_file','edit_file','select_task'} & options.keys())
        self.state.start_session()
        await self.send('是谁', reply('新会话'))
        self.assertNotIn(text, str(self.model.calls[-1][1]))

    async def test_native_plan_follows_its_own_task_only(self):
        plan = [dict(content='核对区域',status='in_progress')]
        await self.send('真实路网', *select(REAL,'place_area'),
                        ('write_todos', {'todos':plan}), reply('请提供地名'))
        task = self.state.active_task
        self.assertEqual(task.plan,plan)
        await self.send('先做简化路网', *select(SIMPLE,intent='new'),reply('多大的网格？'))
        self.assertEqual(self.state.active_task.plan,[])
        await self.send('恢复',('resume_task',dict(task_id=task.task_id)),reply('继续'))
        self.assertEqual(self.state.active_task.plan,plan)

    async def test_reject_hidden_tools_and_unregistered_paths(self):
        await self.send('检查', ('read_file',dict(file_path='/etc/passwd')),
                        ('write_file',dict(file_path='/skills/fake',content='x')),
                        ('submit_task',{}), reply('无法执行'))
        self.manager.submit_network.assert_not_awaited()
        self.assertIsNone(self.state.active_task)
        self.assertNotIn('/etc/passwd',str(self.state.current_session().checkpoint))

    async def test_reject_unseen_number_and_invented_confirmation(self):
        await self.send('简化路网',*select(SIMPLE),('update_task',GRID),CHECK,
                        present('1. 默认目录', '默认目录'))
        await self.send('2',('choose_option',dict(index=2)),reply('哪个文件夹？'))
        self.assertIsNone(self.state.active_task.output_mode)
        self.assertNotIn('submit_task',self.model.calls[-1][0])

    async def test_no_fixed_fallback_or_repeat_after_submission(self):
        await self.grid()
        self.manager.submit_network.return_value = dict(job_id='j1',status='PENDING',network_id='n')
        self.model.queue.append(('submit_task',{}))
        msg=UserMessage('alice','only',MessageType.TEXT,'确认',session_id=self.state.current_session_id)
        for i in range(2):
            result=await self.engine.handle_dialogue(self.state,msg)
            self.assertIsNone(result.messages[0].text)
            self.assertTrue(result.messages[0].interaction['committed'])
        self.manager.submit_network.assert_awaited_once()

    async def test_dependency_and_report_preserve_parent(self):
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
        from backend.service.dialogue_service import DialogueService
        repo=AsyncMock()
        await self.send('随机车流',*select(TRAFFIC_SKILL,'random'),
                        ('update_task',dict(vehicle_count=11)),reply('使用哪个路网？'))
        parent=self.state.active_task.task_id
        await self.send('先生成简化路网，默认目录',*select(SIMPLE,intent='prerequisite'),
                        ('update_task',GRID),DEFAULT,CHECK,reply('授权生成？','request_confirmation'))
        self.manager.submit_network.return_value = dict(job_id='job',status='PENDING',network_id='net')
        await self.send('确认',('submit_task',{}),reply('已提交'))
        sid=self.state.current_session_id
        repo.load.return_value=self.state
        self.manager.get_job.return_value=dict(status='SUCCESS',network_id='net')
        self.manager.get_network.return_value=dict(id='net',type='network',session_id=sid,filename='net.net.xml')
        self.model.queue.append(reply('使用新网继续'))
        service=DialogueService(repo,self.engine)
        self.assertTrue(await service.resume_job('alice',sid,'job'))
        self.assertFalse(await service.resume_job('alice',sid,'job'))
        self.assertEqual(parent,self.state.active_task.task_id)
        self.assertEqual('net',self.state.active_task.slots['network_id'])
        self.assertEqual(11,self.state.active_task.slots['vehicle_count'])
        self.assertEqual(len(self.state.current_session().turns),3)

    async def test_failed_job_only_restores_unapproved_draft(self):
        from backend.service.dialogue_service import DialogueService
        await self.grid()
        self.manager.submit_network.return_value = dict(job_id='job',status='PENDING',network_id='net')
        await self.send('确认',('submit_task',{}),reply('已受理'))
        self.manager.get_job.return_value=dict(status='FAILED')
        self.model.queue.append(reply('生成失败'))
        repo=AsyncMock()
        repo.load.return_value=self.state
        await DialogueService(repo,self.engine).resume_job('alice',self.state.current_session_id,'job')
        draft=self.state.paused_tasks[-1]
        self.assertIsNone(draft.confirmed_fingerprint)
        await self.send('重试',('resume_task',dict(task_id=draft.task_id)),CHECK,
                        reply('请重新确认','request_confirmation'))
        self.manager.submit_network.assert_awaited_once()

    async def test_agent_sees_independent_requirements_before_choosing_what_to_ask(self):
        import json
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
        self.manager.list_networks.return_value = []
        ask = '用哪份路网？起点、终点和总车数也可以一起给我。'
        msg = await self.send('指定起终点车流', *select(TRAFFIC_SKILL, 'od_pair'),
                              CHECK, reply(ask))
        facts = json.loads(self.model.calls[-1][1][-1].content)['requirements']
        self.assertEqual(set(facts['questions']), {'origin', 'destination', 'vehicle_count'})
        self.assertEqual(facts['role'], 'source_network')
        self.assertEqual(facts['quantity_options'], ['vehicle_count', 'rate_vph'])
        self.assertNotIn('output_choices', facts)
        self.assertNotIn('set_output', self.model.calls[-1][0])
        self.assertEqual(msg.text, ask)

    def test_registration_matches_model_tools_and_worker_dispatch(self):
        from backend.agent.skill_discovery import SKILLS, skill_files
        from backend.skill_runtime.fields import FIELDS
        from backend.skill_runtime.registry import default_registry, GUIDES
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL, METHOD_LABELS
        registry = default_registry()
        self.assertEqual({p.split('/')[2] for p in skill_files()}, set(SKILLS) | set(GUIDES))
        self.assertEqual(set(registry.tasks), set(SKILLS.values()))
        self.assertNotIn('network-visualization-skill', SKILLS)
        for name, kind in SKILLS.items():
            skill = registry.get(name)
            task = registry.tasks[kind]
            self.assertIn(task.selector, task.input_slots)
            self.assertFalse(set(task.input_slots).difference(FIELDS))
            self.assertEqual(task.supports_output_dir, not skill.read_only)
            if skill.read_only:
                self.assertIs(registry.for_query(kind), skill)
            elif name != TRAFFIC_SKILL:
                self.assertIs(registry.for_job(*skill.job_key), skill)
        for method in METHOD_LABELS:
            self.assertEqual(registry.for_job('traffic', method).name, TRAFFIC_SKILL)
        with self.assertRaises(ValueError):
            registry.for_job('traffic')
        with self.assertRaises(ValueError):
            registry.for_job('traffic', 'unknown')
        with self.assertRaises(ValueError):
            registry.for_job('network_query')

    async def test_unresolved_traffic_then_gps_and_switch_to_od(self):
        import json
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
        await self.send('有经纬度，生成车流，时长600秒', *select(TRAFFIC_SKILL),
                        ('update_task',dict(end=600)), CHECK, reply('是轨迹点还是起终点？'))
        task = self.state.active_task
        self.assertNotIn('method', task.slots)
        self.assertEqual(len(task.interaction['items']), 7)
        from backend.skill_runtime.traffic_models import METHOD_LABELS
        self.assertEqual(json.loads(self.model.calls[-1][1][-1].content)['requirements']['options'],
                         list(METHOD_LABELS.values()))
        options = self.model.calls[-1][0]
        fields = options['update_task']['properties']
        self.assertIn('end', fields)
        self.assertFalse({'time_origin','engine','scale','origin','method'} & fields.keys())
        self.assertNotIn('submit_task', options)
        self.assertNotIn('request_confirmation', options)
        await self.send('已有 GPS 轨迹，本地米制坐标', *select(TRAFFIC_SKILL,'gps'),
                        ('read_file',dict(file_path=f'/skills/{TRAFFIC_SKILL}/references/gps.md')),
                        ('update_task',dict(crs='local_xy',gps_fill_gaps_m=10)), reply('请核对路网。'))
        self.assertEqual(self.state.active_task.task_id,task.task_id)
        self.assertEqual(self.state.active_task.slots['method'],'gps')
        self.assertIn('time_origin',self.model.calls[-1][0]['update_task']['properties'])
        await self.send('改成道路起终点', *select(TRAFFIC_SKILL,'od_pair'),
                        reply('请提供起终点。'))
        self.assertEqual(self.state.active_task.task_id,task.task_id)
        self.assertEqual(self.state.active_task.slots,dict(end=600,method='od_pair'))

    async def test_traffic_choice_follows_visible_subset_not_registry_order(self):
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
        question = '数据是怎样记录的？\n1. **GPS 轨迹**：逐点采样\n2. **经纬度 OD 数据**：每行一趟'
        await self.send('经纬度生成车流', *select(TRAFFIC_SKILL), CHECK,
                        present(question, 'GPS 轨迹', '经纬度 OD 数据'))
        await self.send('3', ('choose_option', dict(index=3)), CHECK, present(question, 'GPS 轨迹', '经纬度 OD 数据'))
        self.assertNotIn('method', self.state.active_task.slots)
        await self.send('1', ('choose_option', dict(index=1)), reply('请提供路网。'))
        self.assertEqual(self.state.active_task.slots['method'], 'gps')

    def test_traffic_method_guide_and_references(self):
        from backend.agent.skill_discovery import skill_files, choices, SKILLS
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL, METHOD_LABELS
        from backend.infrastructure.sumo.traffic_methods import BUILDERS
        self.assertEqual([n for n,k in SKILLS.items() if k=='traffic_generation'],[TRAFFIC_SKILL])
        self.assertEqual(set(choices(TRAFFIC_SKILL)),set(BUILDERS))
        self.assertEqual(len(BUILDERS),7)
        root = f'/skills/{TRAFFIC_SKILL}/'
        body = skill_files()[root + 'SKILL.md']
        for method in METHOD_LABELS:
            self.assertIn(METHOD_LABELS[method], body)
            path = 'references/' + method.replace('_','-') + '.md'
            self.assertIn(path, body)
            self.assertIn(method, skill_files()[root + path])

    def test_traffic_migration_preserves_method_and_revokes_approval(self):
        from scripts.migrate_agent_tasks import migrate
        from backend.domain.task_context import TaskContext
        from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
        old = TaskContext('traffic_generation', skill='traffic-geo-od-generation-skill',
                          status='waiting_approval', slots=dict(method='geo_od',inputs={'od_data':'file'}),
                          confirmed_fingerprint='old',interaction={'id':'old'})
        self.state.start_active_task(old)
        original = self.state.to_dict()
        result = migrate(original)
        self.assertEqual(migrate(result),result)
        task = result['active_task']
        self.assertEqual(task['skill'],TRAFFIC_SKILL)
        self.assertEqual(task['slots'],old.slots)
        self.assertFalse(task['interaction'])
        self.assertIsNone(task['confirmed_fingerprint'])
        original['active_task']['slots']['method']='gps'
        with self.assertRaises(ValueError):
            migrate(original)

    async def test_schema_for_every_registered_operation(self):
        from backend.agent.skill_discovery import choices
        from backend.agent.contracts import tools
        from backend.agent.turn import Turn
        from backend.agent.skill_discovery import SKILLS
        for skill in SKILLS:
            for operation in choices(skill):
                with self.subTest(skill=skill,operation=operation):
                    state=DialogueState('owner')
                    state.start_session()
                    state.begin_turn(UserMessage('owner','test',MessageType.TEXT,'需求'))
                    turn=Turn(self.engine,state)
                    turn.read.add(skill)
                    for action, values in select(skill,operation)[1:]:
                        await turn.act(action,tools(turn)[action][0].model_validate(values))
                    self.assertEqual(skill,state.active_task.skill)
                    self.assertIn("validate_task", tools(turn))
                    self.assertNotIn('submit_task',tools(turn))

    async def test_migration_is_idempotent(self):
        from scripts.migrate_agent_tasks import migrate
        await self.grid()
        old=self.state.to_dict()
        for obj in (old,old['sessions'][0]['context']):
            task=self.state.active_task.to_dict()
            task.update(flow_id=task.pop('kind'),step_id='confirm',summary='old')
            obj['active_task']=task
        result=migrate(old)
        self.assertEqual(result,migrate(result))
        self.assertFalse(result['active_task']['interaction'])
        self.assertIsNone(result['active_task']['confirmed_fingerprint'])
        self.assertEqual(result['active_task']['slots'],old['active_task']['slots'])

    async def test_intervening_turn_cannot_authorize_old_snapshot(self):
        await self.grid()
        await self.send('什么是车道',reply('解释'))
        await self.send('确认',reply('重新核对'))
        self.assertNotIn('submit_task',self.model.calls[-1][0])
        self.manager.submit_network.assert_not_awaited()

    async def test_negative_radius_and_cancellation(self):
        await self.send('真实路网，半径-300米',*select(REAL,'coordinate_radius'),
                        ('update_task',dict(radius_km=0.3)),CHECK,reply('半径需要为正'))
        self.assertNotIn('radius_km',self.state.active_task.slots)
        task=self.state.active_task.task_id
        result=await self.send('取消',('cancel_task',dict(task_id=task)),reply('本次不再继续'))
        self.assertIsNone(self.state.active_task)
        self.assertEqual(['cancelled'],result.interaction['events'])

    async def test_explicit_source_tokens(self):
        nid=str(uuid4())
        await self.send(f'查询路网 {nid}',*select('network-query-skill','summary'),
                        ('update_task',dict(network_id='[资源1]')),reply('核对该路网'))
        self.assertEqual(nid,self.state.active_task.slots['network_id'])

    async def test_custom_directory_excluded_from_model_payload(self):
        import tempfile
        with tempfile.TemporaryDirectory() as path:
            await self.grid()
            answer = await self.send('改为 '+path,('set_output',dict(mode='custom')),CHECK,
                                     reply('改用指定目录，重新确认？','request_confirmation'))
            self.assertEqual(path,answer.interaction['directory'])
            self.assertNotIn(path,str(self.model.calls[-1][1]))
            self.assertNotIn(path,answer.text)
