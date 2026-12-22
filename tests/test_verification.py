"""Negative controls for evidence, recovery, retry and publication boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from xml.etree.ElementTree import Element

from backend.agent.recovery.policy import Recovery
from backend.agent.verification.decision import capture, validate_scope
from backend.agent.verification.models import Conflict, Review
from backend.agent.verification.reviewer import before_execution
from backend.agent.verification.response import check_draft, inconsistent_count
from backend.domain.task_context import TaskContext
from backend.infrastructure.sumo.network_edit import _permission_change
from backend.infrastructure.sumo.traffic_edit import _verify_changes
from backend.skill_runtime.output import OutputRun


def example(kind='network_edit'):
    task = TaskContext(kind=kind)
    return NS(state=NS(active_task=task, paused_tasks=[], current_session_id='unit'),
              workspace=NS(current_ids=[]), approved=False, confirming=False, ready=False,
              queried=False, read=set(), event_id='unit', committed=False,
              transition=None, defer_resume=False, receipt={}, events=[], terminal=None, query_ready=False, recovery=Recovery())


class VerificationTests(IsolatedAsyncioTestCase):
    def test_no_numbered_tool_for_open_file_request(self):
        from backend.agent.guidance import presentation_schema
        task = TaskContext(kind='network_query')
        task.interaction = dict(role='source_network', items=[])
        self.assertIsNone(presentation_schema(task))
        task.interaction['items'] = [dict(label='my.net.xml')]
        self.assertIsNotNone(presentation_schema(task))

    async def test_full_network_view_carries_verified_counts(self):
        from unittest.mock import AsyncMock
        from backend.agent.tools.network_tasks import ExecuteNetworkQuery
        totals = dict(edge_count=48, junction_count=21, lane_count=48)
        manager = NS(source_catalog=AsyncMock(return_value=NS(
            source_sha256='abc', summary=lambda: dict(totals, location='extra'))))
        task = NS(slots={'network_id':'grid'}, payload={'operation':'visualize'})
        result = await ExecuteNetworkQuery(manager).run(NS(user_id='u', active_task=task))
        self.assertEqual(result.totals, totals)
        self.assertEqual(result.visualization['operation'], 'network')

    def test_no_implicit_default_for_explicit_time_bins(self):
        from backend.agent.verification.decision import check_interval
        task = TaskContext(kind='traffic_query', slots=dict(traffic_query_action='time_distribution'))
        for phrase, seconds in [('按30秒间隔统计',30), ('按每600秒一个区间，统计发车',600),
                                ('每2分钟一组',120), ('按-3秒间隔统计',-3)]:
            check_interval(task, phrase, 'one')
            self.assertEqual(task.slots['interval'], seconds)
        check_interval(task, '不要按30秒间隔统计', 'two')
        self.assertEqual(task.parameter_sources['interval']['event'], 'one')

    def test_catalog_verifies_full_search_name(self):
        from backend.infrastructure.sumo.network_query import NetworkCatalog
        catalog = NetworkCatalog.__new__(NetworkCatalog)
        catalog._name_index = {'大学城中大东二路': {'one'}, '人民路': {'two'}}
        for proposed in (None, '中大东二路', '大学城中大东二路'):
            self.assertEqual(catalog.exact_search_name('我想按路名搜索道路。在附件中查找大学城中大东二路，列出编号', proposed),
                             '大学城中大东二路')
        self.assertIsNone(catalog.exact_search_name('搜索大学城中大东二路', '人民路'))
        self.assertIsNone(catalog.exact_search_name('搜索大学城中大东二路，搜索人民路', None))
        self.assertIsNone(catalog.exact_search_name('查找不存在的街道', None))

    def test_edit_tool_reports_precise_errors_and_keeps_partial_input(self):
        import json
        from backend.agent.parameters import slot_schema
        from backend.skill_runtime.registry import task_spec
        from pydantic import ValidationError
        schema = slot_schema('network_edit', include={'connections_json', 'new_edge_json'})
        for args in (dict(action='remove'),dict(from_lane=-1),{}):
            with self.assertRaises(ValidationError):
                schema(connections_json=[args])
        with self.assertRaises(ValidationError):
            schema(new_edge_json={'geometry':'guess'})
        turn = example()
        spec = task_spec('network_edit')
        for row in (dict(from_lane=0,from_edge='east'),dict(to_edge='north',to_lane=0,action='delete')):
            patch = schema(connections_json=[row]).model_dump(exclude_none=True)
            spec.rules.apply_updates(turn.state, spec, patch)
        self.assertEqual(json.loads(turn.state.active_task.slots['connections_json']),
                         [dict(from_edge='east',from_lane=0,to_edge='north',to_lane=0,action='delete')])

    def test_non_target_lane_and_explicit_correction(self):
        task = TaskContext(kind='network_edit',slots={'edge_ids':['1322773462#0']})
        capture(task, '只禁止车道 ID 1322773462#0_0 上的货车')
        with self.assertRaises(Conflict):
            validate_scope(task, 'set_permissions')
        task.slots = {'lane_ids':['1322773462#0_0']}
        validate_scope(task, 'set_permissions')
        capture(task, '改成整条道路 ID 1322773462#0')
        task.slots = {'edge_ids':['1322773462#0']}
        validate_scope(task, 'set_permissions')
        task.slots['edge_ids'].append('1322773462#1')
        with self.assertRaises(Conflict):
            validate_scope(task, 'set_permissions')

    def test_single_junction_never_expands_to_whole_network(self):
        task = TaskContext(kind='network_query')
        capture(task, '查路口 ID 12684994583 的连接')
        validate_scope(task,'connections')
        self.assertEqual(task.slots['junction_id'],'12684994583')
        task.slots['junction_id'] = '123'
        with self.assertRaises(Conflict):
            validate_scope(task,'connections')

    def test_permission_delta_preserves_other_restrictions(self):
        change = NS(allow=None,disallow=['truck'],permission_mode='add')
        lane = Element('lane',disallow='bus')
        self.assertEqual(_permission_change(lane,change),('disallow',['bus','truck']))
        self.assertEqual(_permission_change(Element('lane',allow='bus truck'),change),('allow',['bus']))
        change.permission_mode = 'remove'
        self.assertEqual(_permission_change(Element('lane',disallow='bus truck'),change),('disallow',['bus']))

    def test_observed_counts_only(self):
        receipt = dict(totals=dict(connection_count=2, vehicle_count=581, matching_vehicles=128))
        self.assertFalse(inconsistent_count('共 **2** 条连接，车辆总数：581 辆，途经这里的共128辆',receipt))
        for claim in ('共 7,715 条车道连接','车辆总数：12 辆','经过该道路的有 581 辆'):
            self.assertIsNotNone(inconsistent_count(claim,receipt))

    def test_reroute_requires_new_path_and_preserves_od(self):
        def car(edges):
            return NS(id='v',depart=5,origin='a',destination='c',edges=edges,type_id='p',vclass='passenger')
        edit = NS(op='reroute',catalog=NS(vehicles=[car(('a','b','c'))]),removed=set(),
                  replacements={'v':None},added=[],meta={'matched_edges':['b']})
        actual = NS(vehicles=[car(('a','d','c'))])
        _verify_changes(edit,actual)
        with self.assertRaises(ValueError):
            _verify_changes(edit,edit.catalog)
        edit.replacements.clear()
        with self.assertRaises(ValueError):
            _verify_changes(edit,actual)

    async def test_cancel_and_resume_must_reach_their_target(self):
        from backend.agent.turn import requested_transition
        turn = example()
        for text in ('取消限速', '怎么取消当前任务？', '不要取消', '取消货车禁行'):
            self.assertIsNone(requested_transition(turn.state, text))
        turn.transition = requested_transition(turn.state, '请取消当前任务。')
        from backend.agent.contracts import tools
        self.assertEqual(turn.transition, 'cancel_task')
        self.assertEqual(set(tools(turn)), {'cancel_task'})
        self.assertEqual(await check_draft(turn, '当前任务已取消。', []), 'missing_transition')
        turn.state.paused_tasks = [turn.state.active_task]
        turn.state.active_task = None
        turn.transition = requested_transition(turn.state,'恢复刚才挂起的任务。继续修改。')
        self.assertEqual(turn.transition, 'resume_task')
        self.assertEqual(set(tools(turn)), {'resume_task'})
        with self.assertRaises(ValueError):
            tools(turn)['resume_task'][0](task_id='another-session')

    async def test_no_binding_if_file_does_not_match(self):
        turn = example('network_generation')
        turn.files = []
        turn.workspace = NS(current_ids=['csv'], candidates=lambda rid: [], rejected=set(), unique_source=lambda: None)
        with patch('backend.agent.verification.response.review',return_value=Review(verdict='missing_binding')):
            self.assertIsNone(await check_draft(turn, '该 CSV 不含多边形，请换用 GeoJSON。', []))

    def test_continue_does_not_duplicate_paused_draft(self):
        from backend.agent.turn import Turn
        turn = Turn.__new__(Turn)
        turn.__dict__.update(vars(example()))
        skill = 'network-edit-skill'
        turn.read.add(skill)
        turn.goal = '先查另一个路网。'
        turn.state.active_task.skill = skill
        turn.state.paused_tasks = [turn.state.active_task]
        turn.state.active_task = None
        with self.assertRaisesRegex(ValueError, 'resume_existing_task'):
            turn.select(NS(name=skill, operation='undetermined', intent='continue'))
        self.assertEqual(len(turn.state.paused_tasks), 1)
        self.assertIsNone(turn.state.active_task)

    async def test_only_preflight_can_retry_reviewer_timeout_once(self):
        from unittest.mock import AsyncMock
        from backend.agent.verification.reviewer import review
        turn = example()
        turn.event = {}
        turn.state.active_task = None
        turn.state.current_session = lambda: NS(checkpoint={})
        call = AsyncMock(side_effect=[TimeoutError(), Review(verdict='accept'), TimeoutError()])
        turn.engine = NS(agent=NS(_structured=call))
        self.assertEqual((await review(turn,'before_execution')).verdict, 'accept')
        self.assertEqual(call.await_count, 2)
        self.assertIsNone(await review(turn,'response',draft='test'))
        self.assertEqual(call.await_count, 3)

    def test_review_rollback_preserves_automatic_binding_and_revokes_preview(self):
        from backend.agent.turn import Turn
        turn = Turn.__new__(Turn)
        turn.__dict__.update(vars(example()))
        turn.state.focused_object = None
        turn.workspace.bound = {}
        turn.workspace.current_ids = ['sent']
        turn.save_inputs()
        task = turn.state.active_task
        task.slots['network_id'] = 'verified'
        turn.workspace.current_ids.clear()
        turn.workspace.bound[task.task_id, 'source_network'] = 'sent'
        turn.save_inputs()
        task.payload = {'bad':'preview'}
        turn.confirming = True
        turn.restore_inputs()
        self.assertFalse(turn.confirming)
        self.assertEqual(turn.state.active_task.payload, {})
        self.assertEqual(turn.state.active_task.slots['network_id'], 'verified')
        self.assertEqual(turn.workspace.current_ids, [])
        self.assertEqual(turn.workspace.bound[task.task_id, 'source_network'], 'sent')

    async def test_semantic_review_never_substitutes_for_binding(self):
        turn = example()
        with patch('backend.agent.verification.reviewer.review') as review:
            review.return_value = Review(verdict='missing_binding',evidence=['different namespaces'])
            await before_execution(turn,turn.state.active_task,'set_speed')
            review.return_value = Review(verdict='scope_mismatch',affected_fields=['lane_ids'],
                                         evidence=['one lane requested, whole road selected'])
            with self.assertRaises(Conflict):
                await before_execution(turn,turn.state.active_task,'set_speed')
            review.return_value = None
            with self.assertRaisesRegex(Conflict,'review_unavailable'):
                await before_execution(turn,turn.state.active_task,'set_speed')

    async def test_accepted_job_cannot_claim_completion_or_trigger_replay(self):
        turn = example()
        turn.committed = True
        turn.receipt = dict(submitted=True,status='PENDING')
        self.assertIsNone(await check_draft(turn,'请求已受理，等待处理。',[]))
        self.assertEqual(await check_draft(turn,'已生成文件。',[]),'revise_response')
        turn.recovery.reject(turn,'submit_task',TimeoutError())
        self.assertTrue(turn.recovery.exhausted)

    def test_stalled_replans_are_bounded_and_do_not_discard_completed_steps(self):
        turn = example()
        task = turn.state.active_task
        task.plan = [dict(status='completed'),dict(status='pending')]
        recovery = turn.recovery
        for _ in range(3):
            for name in ['update_task','validate_task']*2:
                recovery.reject(turn,name,ValueError('invalid_target'))
        self.assertEqual(task.plan,[dict(status='completed')])
        self.assertTrue(recovery.exhausted)
        self.assertEqual(recovery.replans,2)
        self.assertLessEqual(len(task.recovery_history),8)

    def test_progress_requires_new_data(self):
        turn = example()
        turn.recovery.check(turn,'validate_task',{})
        turn.state.active_task.plan.append(dict(status='pending'))
        with self.assertRaisesRegex(ValueError,'unchanged_tool'):
            turn.recovery.check(turn,'validate_task',{})
        turn.state.active_task.slots['speed_kmh']=30
        turn.recovery.check(turn,'validate_task',{})

    def test_exclusive_publication_rolls_back_own_outputs(self):
        with TemporaryDirectory() as folder:
            run = OutputRun(Path(folder))
            a = run.reserve('.osm.xml','road')
            b = run.reserve('.net.xml','road')
            for path in [a,b]:
                path.write_bytes(b'candidate')
                self.assertFalse((Path(folder)/path.name).exists())
            other = Path(folder)/b.name
            other.write_bytes(b'unrelated')
            with self.assertRaises(FileExistsError):
                run.finish(dict(validated=True))
            run.fail(ValueError('failed'))
            self.assertFalse((Path(folder)/a.name).exists())
            self.assertEqual(other.read_bytes(),b'unrelated')
            self.assertFalse(a.exists())
