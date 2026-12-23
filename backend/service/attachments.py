"""Resolve session attachments and bind only explicit, verified domain inputs."""
import asyncio
from backend.domain.messages import FocusedObject
from backend.infrastructure.logging import logger
from backend.domain.validation import InputError
from backend.service.resource_service import bind, resolve_object, FILE_MODES
from backend.service.upload_service import register_files
from backend.skill_runtime.registry import task_spec
from backend.skill_runtime.traffic_models import allowed_roles
from backend.uploads.workspace import load, MAX_BATCH


class AttachmentWorkspace:
    def __init__(self, turn):
        self.turn = turn
        self.state = turn.state
        self.manager = turn.manager
        self.current_ids = []
        self.bound = {}
        self.rejected = set()

    @property
    def entries(self):
        return self.state.current_session().attachments

    async def _resolve(self, ref):
        key, kind = ref['resource_id'], ref['type']
        if kind == 'file':
            record = await asyncio.to_thread(load, self.manager.upload_store, self.state.user_id,
                                             self.state.current_session_id, key)
            return record, kind
        record, actual = await resolve_object(self.manager, self.state, FocusedObject(key, kind))
        if not record:
            raise ValueError('资源不存在或不属于当前会话')
        return record, actual

    async def receive(self):
        refs = self.turn.message.attachments
        if not refs:
            return
        received = {}
        total = 0
        for ref in refs:
            rid = ref['resource_id']
            if rid in received or (rid in self.entries and self.entries[rid]['type'] != ref['type']):
                raise ValueError('附件标识冲突')
            record, kind = await self._resolve(ref)
            if kind == 'file':
                total += record['size']
                if total > MAX_BATCH:
                    raise ValueError('附件合计不能超过 64 MiB')
            received[rid] = dict(**ref, name=record.get('filename') or record.get('name') or kind,
                                 candidate_roles=record.get('profile', {}).get('candidate_roles')
                                 or record.get('available_modes') or [record.get('role') or kind])
        if not self.state.active_task and len(refs) == 1 and not self.turn.text and kind in {'network', 'demand'}:
            from backend.service.demand_sources import pair_selection
            focus = FocusedObject(rid, ref['type'], received[rid]['name'],
                                  {k: record[k] for k in ('role', 'parent_network_id') if k in record})
            pair_selection(self.state, focus)
            self.state.set_focused_object(focus)
        self.entries.update(received)
        self.current_ids = list(received)
        self.turn.event['attachments'] = list(received.values())
        logger.bind(session_id=self.state.current_session_id).info('[附件接收] 本轮 {} 份，尚未绑定', len(refs))

    def list_files(self):
        return list(self.entries.values())[-100:]

    async def inspect(self, rid):
        if rid not in self.entries:
            raise ValueError('请使用本会话已发送的附件编号')
        record, _ = await self._resolve(self.entries[rid])
        return {**self.entries[rid], **{k: record[k] for k in
                ('profile', 'size', 'version', 'available_modes', 'bbox', 'parameters') if k in record}}

    def roles(self):
        task = self.state.active_task
        roles = set(task_spec(task.kind).resources)
        if task.slots.get('query_action') != 'compare':
            roles.discard('comparison_network')
        if task.kind == 'traffic_generation':
            method = task.slots.get('method')
            roles &= {'source_network'} | (allowed_roles(method) if method else set())
        if task.slots.get('area_mode'):
            roles -= FILE_MODES - {task.slots['area_mode']}
        return sorted(roles)

    def candidates(self, rid):
        task = self.state.active_task
        resources = task_spec(task.kind).resources
        ref = self.entries[rid]
        roles = set(self.roles())
        matches = roles.intersection(ref['candidate_roles'])
        if not matches and ref["type"] != "file":
            matches = {r for r in roles if resources[r] == ref['type']}
        expected = task.interaction.get('role') or task.slots.get('upload_role')
        if expected in matches:
            return [expected]
        return sorted(matches)

    def unique_source(self):
        """Only one newly sent, unambiguous source. Never infer replacements or file methods."""
        if len(self.current_ids) != 1 or len(self.turn.message.attachments) != 1:
            return
        rid, = self.current_ids
        matches = self.candidates(rid)
        if len(matches) != 1:
            return
        role, = matches
        slot = {'source_network': 'network_id', 'source_demand': 'demand_id'}.get(role)
        task = self.state.active_task
        if slot and not task.slots.get(slot) and role not in task.resources:
            return role, rid

    async def bind(self, role, rid):
        if not rid:
            if len(self.current_ids) != 1:
                raise ValueError('多份附件需要分别指定 resource_id')
            rid = self.current_ids[0]
        if rid not in self.entries:
            raise ValueError('未知附件')
        task = self.state.active_task
        resources = task_spec(task.kind).resources
        ref = self.entries[rid]
        if role == 'auto':
            matches = self.candidates(rid)
            if len(matches) != 1:
                raise InputError('E08','ambiguous_role',matches,'ambiguous_or_incompatible_attachment',
                                 evidence={'candidates': matches}, action='inspect_resource')
            role, = matches
        if role not in self.roles():
            raise InputError('E08','role_unavailable',[role],'role_not_available_for_operation')
        previous = self.bound.get((task.task_id, role))
        if previous:
            if previous != rid:
                raise InputError('E08','duplicate_role',[role],'role_already_bound_this_turn',action='clarify_user')
            return dict(bound=role, resource_id=rid, remaining=self.current_ids)
        record, kind = await self._resolve(ref)
        if kind == 'file':
            record, body = await asyncio.to_thread(load, self.manager.upload_store, self.state.user_id,
                                                   self.state.current_session_id, rid, with_bytes=True)
            kind = resources[role]
            if kind == 'network' or role in FILE_MODES:
                control = dict(resource_type=kind)
            elif role == 'source_demand':
                if not record['name'].lower().endswith('.rou.xml'):
                    raise InputError('E08','unexpected_role',[role],'需要车流 .rou.xml 文件')
                control = dict(resource_type='demand_pair')
            else:
                control = dict(resource_type='demand_input', role=role, roles=[role])
            detected = ref.get('candidate_roles', [])
            if detected and role not in detected and record['name'].lower().endswith('.xml'):
                raise InputError('E08','unexpected_xml_role',[role],'文件内容和当前用途不符',
                                 evidence={'expected_role':role, 'detected_roles':detected})
            control['role'] = role
            record, = await register_files(self.manager, self.state, control, [(body, record['name'])],
                                           planner=self.turn.engine.agent, note=self.turn.goal)
        elif kind == 'region_input':
            kind = role
        bind(self.state, record, kind, role)
        if kind == 'network':
            self.state.set_focused_object(FocusedObject(record['id'], kind, record.get('filename', '')))
        self.bound[task.task_id, role] = rid
        self.rejected.discard(rid)
        if rid in self.current_ids:
            self.current_ids.remove(rid)
        logger.bind(session_id=self.state.current_session_id, task_id=task.task_id).info(
            '[附件绑定] 附件={} 角色={} 资源={}', rid, role, record['id'])
        return dict(bound=role, resource_id=rid, remaining=self.current_ids)
