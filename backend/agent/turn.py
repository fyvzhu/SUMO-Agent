"""One isolated turn. Actions return observations, never assistant prose."""
import asyncio
from copy import deepcopy
from pydantic import ValidationError
import re

from backend.domain.task_context import TaskContext
from backend.infrastructure.logging import logger
from backend.domain.messages import FocusedObject
from backend.agent.evidence import user_goal, remember
from backend.agent.skill_discovery import choices, SKILLS, scope
from backend.agent.tools.inspection import execute
from backend.service.path_inputs import split_paths, bind_paths
from backend.service.resource_service import resolve_object
from backend.domain.confirmation import authorize, can_authorize, invalidate_confirmation
from backend.domain.interaction import ask, numbered_choices
from backend.domain.output_choice import output_gap, set_mode, directory_choice
from backend.domain.network_parameters import explicit_confirmation
from backend.domain.validation import InputError, validation_issue
from backend.domain.quantities import explicit_edit
from backend.domain.source_selection import initial_sources, NETWORK_KEYS, DEMAND_KEYS, _reuse, _focus_ids
from backend.skill_runtime.registry import NETWORK, task_spec
from backend.service.attachments import AttachmentWorkspace
from .guidance import numbered_reply
from .recovery.policy import Recovery
from .recovery.progress import milestone
from .recovery.recovery_verifier import verify
from .verification.decision import capture, check_interval, validate_scope, normalize_quantities, check_lane_change
from .verification.reviewer import before_execution
from .context_builder import requirements, operation, project


def cancellation_requested(text):
    """Require user intent, not an agent deciding to clear its own failed task."""
    if re.search(r'(?:不|别|勿|无需|不用|不要|不必|怎么|如何|能否|可以)\s*(?:再|帮我)?\s*(?:取消|停止|终止|放弃)|[?？]', text):
        return False
    return bool(explicit_confirmation(text) is False or re.search(
        r'(?:取消|停止|终止|撤销|放弃)(?:了|吧|掉)?(?:当前|本次|这个|之前的|这次|刚才的)?(?:(?:信号控制策略|信号控制|信号|仿真|拥堵)?(?:分析|对比|实验)|任务|操作|作业|运行|生成|下载|修改|查询|执行|[。！!，,\s]|$)|算了|不做了',text))


def requested_transition(state, text):
    """Only unambiguous commands have a single eligible target."""
    if state.active_task and re.fullmatch(
        r'(?:请|麻烦)?(?:帮我)?(?:先)?(?:取消|停止|终止|放弃)(?:当前|这个|本次|刚才的)?(?:分析|实验|仿真)?(?:任务|操作)?(?:[，,]\s*(?:不用|不要|无需)(?:再)?(?:生成|执行|继续|下载|修改)了?)?[吧。！!\s]*',
        text.strip()
    ):
        return 'cancel_task'
    if (not state.active_task and len(state.paused_tasks) == 1 and not state.paused_tasks[0].waiting_job
            and re.match(r'^(?:请)?(?:帮我)?恢复(?:刚才|之前|上次)?(?:挂起|暂停)的任务(?:[。！!，,]|$)', text.strip())):
        return 'resume_task'


class Turn:
    verify_recovery = verify

    def __init__(self, engine, state, terminal=None):
        self.engine, self.state = engine, state
        self.manager = engine.job_manager
        self.terminal = terminal
        self.message = state.pending_turn.user_message if not terminal else None
        self.event_id = terminal['job_id'] if terminal else self.message.message_id
        self.text = self.message.text or '' if self.message else ''
        self.files, self.folders, _ = split_paths(self.text)
        self.output_choice = ('custom' if self.folders else
                              directory_choice(self.text) or directory_choice(self.text, standalone=True))
        self.references = {}
        self.goal = user_goal(state, self.references) if not terminal else ''
        self.event = terminal or dict(text=self.goal, input_files=len(self.files), directories=len(self.folders))
        self.read = set()
        self.blocked_input = False
        self.recovery = Recovery()
        self.presentation = None
        self.query_ready = False
        self.review_feedback = None
        self.receipt = {}
        self.running = {}
        self.confirming = False
        self.workspace = AttachmentWorkspace(self)
        self.events = []
        self.defer_resume = bool(re.search(
            r'(?:别|不要|不必|无需|不用|暂不|先不|禁止)\s*(?:再|自动|立即|马上|直接)?\s*(?:恢复|继续原任务)', self.text))
        self.defer_resume |= bool(re.search(r'等我(?:通知|说|确认)|先别继续', self.text))
        self.transition = requested_transition(state, self.text) if not terminal and not self.defer_resume else None
        self.ready = self.committed = self.queried = False
        self.object = self.chart = self.visualization = None
        task = state.active_task
        if task and task.skill:
            self.read.add(task.skill)
        self.approved = bool(not terminal and task and task.status == 'waiting_approval'
                             and can_authorize(state))
        self.correction = None
        if not terminal and task and not self.approved:
            if task.kind in {NETWORK, 'traffic_generation', 'network_edit', 'traffic_edit'}:
                edit = explicit_edit(task.slots, self.text)
                if edit:
                    self.correction = (task.task_id, *edit)
            if task.status == 'waiting_approval':
                self.revoke()

    @property
    def stalled(self):
        task = self.state.active_task
        if not task or len(task.history) < 2:
            return False
        key = milestone(task)
        return all(row.get('milestone') == key for row in task.history[-2:])

    def resumable(self):
        if self.defer_resume or self.terminal:
            return []
        explicit = re.search(r'恢复|继续|接着|重试', self.text) and not re.search(
            r'能否|如何|怎么|[?？]|不继续|别继续', self.text)
        return [t.task_id for t in self.state.paused_tasks if not t.waiting_job
                and (t.status != 'deferred' or explicit)]

    async def receive(self):
        await self.workspace.receive()
        obj = self.message.object
        if not obj:
            return
        job, kind = await resolve_object(self.manager, self.state, obj)
        if not job or kind != 'job':
            raise ValueError('job_unavailable')
        self.event['job'] = {k: job.get(k) for k in ('status','progress','quality','diagnosis')}
        self.object = FocusedObject(obj.id, kind, attributes={'status': job.get('status')})
        self.state.set_focused_object(self.object)

    def save_inputs(self):
        state = self.state
        self._saved = deepcopy((state.active_task, state.paused_tasks, state.focused_object,
                                self.events, self.workspace.current_ids, self.workspace.bound, self.read))

    def restore_inputs(self):
        state = self.state
        (state.active_task, state.paused_tasks, state.focused_object,
         self.events, self.workspace.current_ids, self.workspace.bound, self.read) = self._saved
        if state.active_task:
            self.revoke()
            self.confirming = False

    def revoke(self):
        self.approved = self.ready = self.queried = self.query_ready = False
        task = self.state.active_task
        invalidate_confirmation(task)
        task.status = 'active'

    def suspend(self):
        task = self.state.active_task
        completed_query = self.queried
        self.revoke()
        self.read.discard(task.skill)
        task.status = 'deferred' if self.defer_resume else 'suspended'
        logger.bind(session_id=self.state.current_session_id, task_id=task.task_id).info(
            '[任务切换] event={} skill={} status={}', self.event_id, task.skill,
            'completed' if completed_query else task.status)
        if completed_query:
            self.state.end_active_task()
            self.queried = False
        else:
            self.state.interrupted_active_task()
            self.events.append('interrupted')

    def select(self, arg):
        if arg.name not in self.read or arg.name not in SKILLS:
            raise ValueError('read_executable_skill_first')
        available = choices(arg.name)
        kind = SKILLS[arg.name]
        op = arg.operation
        if len(available) == 1:
            op = next(iter(available))
        if op not in available and op != 'undetermined':
            raise ValueError('invalid_operation')
        # Ground the selection in server-owned input. Never ask the model to
        # transcribe the utterance, normalize units, or echo a local path.
        objective = self.goal or '、'.join(item['name'] for item in self.event.get('attachments', []))
        if not objective:
            raise ValueError('缺少可关联的用户需求或附件')
        task = self.state.active_task
        if (not task and arg.intent == 'continue' and
                any(paused.skill == arg.name for paused in self.state.paused_tasks)):
            raise ValueError('resume_existing_task_or_start_new')
        if task and self.transition == 'resume_task' and 'resumed' in self.events and kind == task.kind and arg.intent == 'new':
            raise ValueError('continue_resumed_task')
        if not task or kind != task.kind or arg.intent != 'continue':
            dependency = arg.intent == 'prerequisite'
            if dependency and (not task or task_spec(kind).produces not in task_spec(task.kind).resources.values()):
                raise ValueError('invalid_dependency')
            repair = (task and not dependency and not self.queried and not task.history
                      and not task.depends_on and any(
                          r.get('issue') == 'wrong_skill' and r.get('event') == self.event_id
                          and r.get('outcome') == 'pending' and r.get('skill') == task.skill
                          for r in task.recovery_history))
            if task and not repair:
                self.suspend()
            new = TaskContext(kind=kind, skill=arg.name, objective=objective,
                              slots=initial_sources(self.state, task_spec(kind)))
            if repair:
                # Reclassify the uncommitted draft. Recheck file roles under the new contract.
                new.task_id = task.task_id
                new.objective = task.objective
                new.recovery_history = task.recovery_history
                for key, rid in list(self.workspace.bound.items()):
                    if key[0] == task.task_id:
                        self.workspace.bound.pop(key)
                        if rid not in self.workspace.current_ids:
                            self.workspace.current_ids.append(rid)
                if task_spec(kind).supports_output_dir and task.output_mode:
                    new.output_mode = task.output_mode
                    if 'output_dir' in task.slots:
                        new.slots['output_dir'] = task.slots['output_dir']
                self.revoke()
            if dependency:
                task.depends_on = new.task_id
            self.state.start_active_task(new)
            task = new
        fixed, _ = scope(kind, op, available.get(op))
        if task.skill != arg.name or any(task.slots.get(k) != v for k, v in fixed.items()):
            self.revoke()
            task.skill = arg.name
        self.read.add(arg.name)
        self.apply({k: v for k, v in fixed.items() if task.slots.get(k) != v})
        logger.bind(session_id=self.state.current_session_id, task_id=task.task_id).info(
            '[Agent] 已选择任务 kind={} skill={} operation={}', kind, task.skill, op)
        return project(task)

    def apply(self, values):
        task = self.state.active_task
        if not values:
            return
        spec = task_spec(task.kind)
        self.revoke()
        spec.rules.apply_updates(self.state, spec, values)
        task.parameter_sources = {k: v for k, v in task.parameter_sources.items() if k in task.slots}
        capture(task, self.goal)
        for key in values.keys() & task.slots.keys():
            task.parameter_sources[key] = dict(event=self.event_id, kind='selection' if key in
                (spec.selector, 'area_mode') else 'input', excerpt=self.goal[:240])

    def capture_output(self, task):
        if (self.output_choice and not task.output_mode and len(self.folders) <= 1
                and task_spec(task.kind).supports_output_dir):
            set_mode(task, self.output_choice)
            if self.folders:
                task.slots['output_dir'] = self.folders[0]

    def update(self, values):
        task = self.state.active_task
        if 'strategies' in values:
            from backend.infrastructure.sumo.signals.controllers import user_selection
            values['strategies'] = user_selection(task, self.text, values['strategies'])
        reuse_net, reuse_demand = _reuse(self.text)
        focus = _focus_ids(self.state.focused_object, pair=reuse_demand)
        for key in (*NETWORK_KEYS, *DEMAND_KEYS, 'other_network_id'):
            if not values.get(key):
                continue
            if key in ('network_id','demand_id') and values[key] == task.slots.get(key):
                values.pop(key)
                continue
            if str(values[key]) in self.references:
                values[key] = self.references[values[key]]
            if str(values[key]) not in self.text:
                raise ValueError('unverified_source_reference')
        if 'source_network' in task_spec(task.kind).resources:
            if reuse_net and focus[0] and not set(NETWORK_KEYS).intersection(values):
                values['network_id'] = focus[0]
            if reuse_demand and focus[1] and 'source_demand' in task_spec(task.kind).resources:
                values.setdefault('demand_id', focus[1])
        sources = {}
        try:
            sources = normalize_quantities(task, values, self.text, self.event_id)
            self.apply(values)
        except (InputError, ValidationError) as exc:
            issue = validation_issue(exc)
            invalid = set(issue['affected_fields'])
            # Keep only independent fields. Validate that subset before updating the rollback snapshot.
            if not invalid or not invalid.intersection(values):
                raise
            if isinstance(exc, ValidationError) and task.kind != NETWORK:
                raise
            for key in invalid.intersection(values):
                task.slots.pop(key, None)
                task.parameter_sources.pop(key, None)
            self.revoke()
            self.apply({k: v for k, v in values.items() if k not in invalid})
            task.parameter_sources.update({k:v for k,v in sources.items() if k in task.slots})
            self.capture_output(task)
            self.save_inputs()
            raise
        task.parameter_sources.update({k:v for k,v in sources.items() if k in task.slots})
        return project(task)

    async def bind_files(self, role, resource_id):
        task = self.state.active_task
        if resource_id or self.workspace.current_ids:
            result = await self.workspace.bind(role, resource_id)
            self.revoke()
            return result
        self.revoke()
        if self.files:
            issue = await bind_paths(self.engine, self.state, self.files)
            self.files = []
            self.blocked_input |= bool(issue)
            if issue:
                self.recovery.record(self, 'bind_resource', issue.issue, 'validation')
                return dict(task=project(task), issue=str(issue), validation=issue.issue)
            return dict(task=project(task))
        raise ValueError('specify_session_attachment_id')

    async def validate(self, query=False):
        task = self.state.active_task
        spec = task_spec(task.kind)
        if self.blocked_input:
            return dict(ready=False, rejected_input=True)
        if self.approved:
            return dict(authorized=True, snapshot=task.payload)
        source = self.workspace.unique_source()
        if source and not self.files:
            await self.bind_files(*source)
            # The workspace now owns a verified resource. A later preview or
            # review failure must not detach it or register the upload again.
            self.save_inputs()
        if self.files or self.workspace.current_ids or self.workspace.rejected:
            return dict(ready=False, unbound_input=True,
                        candidates={rid: self.workspace.candidates(rid) for rid in self.workspace.current_ids})
        self.revoke()
        if self.correction and self.correction[0] == task.task_id:
            _, field, value = self.correction
            if task.slots.get(field) != value:
                self.update({field: value})
        capture(task, self.goal)
        check_interval(task, self.text, self.event_id)
        check_lane_change(task, self.text, self.event_id, operation(task))
        prior = set(task.slots)
        validate_scope(task, operation(task))
        for key in task.slots.keys() - prior:
            task.parameter_sources[key] = dict(event=self.event_id,kind='literal',excerpt=self.goal[:240])
        self.capture_output(task)
        await spec.check(self.manager).run(self.state)
        if task.interaction:
            return dict(ready=False, requirements=requirements(task))
        if not spec.supports_output_dir:
            if not query:
                self.query_ready = True
                return dict(ready=True, operation=operation(task), next_action='run_query')
            await before_execution(self, task, operation(task))
            result = await spec.execute(self.manager).run(self.state)
            if task.interaction:
                return dict(ready=False, requirements=requirements(task))
            self.queried = True
            self.query_ready = False
            self.receipt = self.observe(result, operation(task))
            return self.receipt
        gap = output_gap(task)
        if gap:
            key, reason = gap
            items = [dict(label='默认目录', mode='default'), dict(label='自定义目录', mode='custom')] if key == 'output_mode' else []
            ask(task, reason, slot=key, items=items)
            return dict(ready=False, requirements=requirements(task))
        if task.payload:
            await before_execution(self, task, operation(task))
        self.ready = bool(task.payload)
        return dict(ready=self.ready, snapshot=task.payload, review=task.review, output=task.output_mode,
                    sources=project(task)['evidence']['files'])

    def observe(self, message, tool):
        self.chart = message.chart or self.chart
        self.visualization = message.visualization or self.visualization
        remember(self.state.active_task, tool, message.text or '')
        chart = {k: message.chart[k] for k in ('kind', 'title') if k in message.chart} if message.chart else None
        return dict(tool=tool, result=message.text, totals=message.totals, chart=chart, map=bool(message.visualization))

    async def submit(self):
        task = self.state.active_task
        if not self.approved or not authorize(self.state):
            raise ValueError('missing_user_authorization')
        spec = task_spec(task.kind)
        result = await spec.execute(self.manager).run(self.state)
        self.object = result.object
        self.committed = True
        task.status = 'waiting_tool'
        self.object.attributes.update(task_id=task.task_id, skill=task.skill)
        for parent in self.state.paused_tasks:
            if parent.depends_on == task.task_id:
                parent.waiting_job = dict(job_id=self.object.id, resource_type=spec.produces)
        self.state.pending_turn.submitted = task.to_dict()
        self.state.end_active_task()
        accepted = task.payload
        if task.skill == 'signal-control-skill':
            accepted = {key: task.payload[key] for key in ('strategies','begin','end','baseline','primary','seeds')}
        return dict(submitted=True, skill=task.skill, status=self.object.attributes.get('status'),
                    accepted_parameters=accepted, output=task.output_mode)

    async def act(self, name, arg):
        state = self.state
        task = state.active_task
        if numbered_reply(self) and name in ('select_task', 'update_task', 'set_output'):
            raise ValueError('choose_visible_option_by_number_first')
        if name == 'list_files':
            return self.workspace.list_files()
        if name == 'inspect_file':
            return await self.workspace.inspect(arg.resource_id)
        if name == 'request_confirmation':
            if not self.ready or self.blocked_input or not task.payload:
                raise ValueError('confirmation_without_snapshot')
            self.confirming = True
            return dict(snapshot=task.payload, output=task.output_mode, review=task.review)
        if name == 'select_task':
            return self.select(arg)
        if name == 'update_task':
            return self.update(arg.model_dump(exclude_none=True))
        if name == 'choose_option':
            if self.text.strip() != str(arg.index):
                raise ValueError('number_not_in_user_reply')
            item = numbered_choices(task.interaction).get(arg.index)
            if not item:
                raise ValueError('option_not_shown')
            if 'mode' in item:
                self.revoke()
                set_mode(task, item['mode'])
            else:
                self.apply(dict(item['updates']))
            return project(task)
        if name == 'set_output':
            if len(self.folders) > 1:
                raise ValueError('multiple_output_paths')
            if self.output_choice != arg.mode:
                raise ValueError('user_directory_choice_required')
            self.revoke()
            set_mode(task, self.output_choice)
            if self.folders:
                task.slots['output_dir'] = self.folders[0]
            return requirements(task)
        if name == 'bind_resource':
            return await self.bind_files(arg.role, arg.resource_id)
        if name in ('run_query','validate_task'):
            result = await self.validate(query=name == 'run_query')
            issue = result.get('requirements', {}).get('validation')
            if issue:
                self.recovery.record(self, name, issue, 'validation')
            self.verify_recovery(result)
            return result
        if name == 'submit_task':
            return await self.submit()
        if name == 'inspect':
            return self.observe(await execute(self.manager, state, arg.tool), arg.tool)
        if name == 'resume_task':
            if arg.task_id not in self.resumable():
                raise ValueError('unknown_paused_task')
            if task:
                self.suspend()
            state.resumed_active_task(task_id=arg.task_id)
            self.events.append('resumed')
            # A different foreground task may have changed the session focus.
            state.focused_object = None
            logger.bind(session_id=state.current_session_id, task_id=arg.task_id).info(
                '[任务恢复] event={} 已恢复草稿，重新核验来源与授权', self.event_id)
            self.revoke()
            task = state.active_task
            if task.skill:
                self.read.add(task.skill)
            result = dict(resumed=project(task), guide=task.skill)
            if self.receipt.get('tool'):
                result['completed_query'] = self.receipt
                result['next_action'] = 'validate_task'
            return result
        if name in ('suspend_task','cancel_task'):
            if arg.task_id != task.task_id:
                raise ValueError('wrong_task')
            if name == 'cancel_task' and not cancellation_requested(self.text):
                raise ValueError('cancel_request_required')
            if name == 'suspend_task':
                self.suspend()
            else:
                self.revoke()
                state.end_active_task()
                task.status = 'cancelled'
                self.events.append('cancelled')
                for parent in state.paused_tasks:
                    if parent.depends_on == task.task_id:
                        parent.depends_on = None
                self.committed = True
            return dict(skill=task.skill, status=task.status)
        if name == 'list_resources':
            owner, sid = state.user_id, state.current_session_id
            rows = await self.manager.list_networks(owner, session_id=sid)
            traffic = await self.manager.list_traffic(owner, sid)
            jobs = await self.manager.list_jobs(owner, session_id=sid)
            store = self.manager.upload_store
            inputs = await asyncio.to_thread(store.list_inputs, owner, sid) if store else []
            regions = await asyncio.to_thread(store.list_regions, owner, sid) if store else []
            self.running = {j['id']: j['status'] for j in jobs if j['status'] in ('PENDING','RUNNING')}
            def inventory(items):
                return [dict(name=r.get('filename') or r.get('name'), role=r.get('role'),
                             modes=r.get('available_modes')) for r in items[:50]]
            return dict(networks=inventory(rows), traffic=inventory(traffic),
                        inputs=inventory(inputs), regions=inventory(regions), running=self.running)
        if name == 'cancel_job' and arg.job_id in self.running:
            if not cancellation_requested(self.text):
                raise ValueError('cancel_request_required')
            result = await self.manager.cancel_job(state.user_id, arg.job_id, session_id=state.current_session_id)
            self.committed = True
            return dict(status=result['status'] if result else 'unavailable')
        raise ValueError('unsupported_tool')
