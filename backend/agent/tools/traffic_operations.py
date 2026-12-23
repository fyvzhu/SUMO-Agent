"""Collect a pair once. Only server-confirmed edits enter the durable worker."""
import asyncio
from backend.skill_runtime.registry import default_registry, task_spec
from collections import Counter

from pydantic import ValidationError
from backend.domain.messages import FocusedObject
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.traffic_catalog import CLASS_NAMES
from backend.infrastructure.sumo.traffic_edit import InsufficientVehicles, preview_edit
from backend.infrastructure.sumo.demand_skills import checked_catalog, SourceMismatch
from backend.service.demand_sources import hydrate_sources, remember_sources
from backend.skill_runtime.demand_models import ADJUST_FIELDS, DemandEdit, DemandQuery, DemandSources
from backend.domain.confirmation import confirmed_payload
from backend.domain.validation import validation_issue
from backend.domain.demand_policy import EDIT, FIELDS, QUERY
from backend.domain.interaction import ActionResult, ask, choice_items
from backend.domain.output_choice import normalize_directory

REQUIREMENTS = {
    'road_name': '道路名称或 Edge ID', 'vehicle_id': '车辆 ID', 'junction_id': '路口 ID，可选进口方向',
    'direction': '车辆调整方式', 'vehicle_count': '车辆数量（正整数）',
    'begin': '开始发车时间（秒）', 'end': '结束发车时间（秒，晚于开始时间）',
    'vehicle_class': '车辆类别', 'origin': '起点道路名称或 Edge ID', 'destination': '终点道路名称或 Edge ID',
    'factor': '车流缩放比例', 'percentage': '绕行比例', 'vehicle_mix': '目标车型比例',
}
ALIASES = {'road_name':'road','vehicle_count':'count'}


def demand_options(slots, operation):
    return {ALIASES.get(k, k): slots[k] for k in FIELDS[operation] if k in slots}


async def demand_sources(manager, state):
    slots = state.active_task.slots
    ids = {key: slots[key] for key in ('network_id', 'demand_id')}
    try:
        files = await manager.demand_files(state.user_id, state.current_session_id, ids)
    except (ValueError, OSError) as exc:
        raise SourceMismatch('所选路网或车流已变化或不可用，请核对文件。') from exc
    return {**ids, **files}


async def query_demand(manager, state, operation):
    sources = await demand_sources(manager, state)
    result = await manager.skill_runtime.invoke(default_registry().for_query('traffic_query').name, {
        **sources, 'operation': operation, **demand_options(state.active_task.slots, operation),
    })
    return ActionResult(**result.metadata)


async def replace_source(manager, state, reason):
    state.active_task.slots['upload_role'] = 'source_demand'
    return await hydrate_sources(manager, state, reason=str(reason))


class ExecuteDemandQuery:
    def __init__(self, manager):
        self.manager = manager

    async def run(self, state):
        op = state.active_task.slots['traffic_query_action']
        try:
            return await query_demand(self.manager, state, op)
        except SourceMismatch as exc:
            return await replace_source(self.manager, state, exc)
        except ValueError as exc:
            return ask(state.active_task, QUERY[op], diagnostic=str(exc), slot='traffic_query_action')


class PrepareDemand:

    def __init__(self, manager):
        self.manager = manager

    async def run(self, state):
        task = state.active_task
        slots = task.slots
        key = task_spec(task.kind).selector
        edit = task.kind == 'traffic_edit'
        labels = EDIT if edit else QUERY
        op = slots.get(key)
        if not op:
            if edit and slots.get('road_name') and 0 < slots.get('factor', 1) < 1:
                target = round(100 * (1 - slots['factor']), 10)
                return ask(task, '路段流量下降时是否保留全网车辆总数',
                           slot=key, reroute_target=target, items=[
                               dict(label='减少出行记录，全网车辆总数也减少',
                                    updates={key: 'scale_local'}),
                               dict(label='保持车辆总数，尝试绕行',
                                    updates={key: 'reroute', 'percentage': target}),
                           ])
            return ask(task, '车流修改操作' if edit else '车流查询内容',
                       items=choice_items(key, labels), slot=key)
        pending = await hydrate_sources(self.manager, state)
        if pending is not None:
            return pending
        fields = FIELDS[op]
        required = ADJUST_FIELDS.get(op, fields)
        missing_fields = [k for k in required if k in REQUIREMENTS and k not in slots]
        options = {}
        runtime = self.manager.skill_runtime
        try:
            sources = await demand_sources(self.manager, state)
            if not edit and not missing_fields:
                DemandQuery(**sources, operation=op, **demand_options(slots, op))
                remember_sources(state)
                return ActionResult()
            if missing_fields:
                catalog = await checked_catalog(DemandSources(**sources), runtime)
                remember_sources(state)
                if 'direction' in missing_fields:
                    items = choice_items('direction', {'increase':'增加车辆', 'decrease':'减少车辆'})
                    return ask(task, '车流调整参数', items=items,
                               questions={k: REQUIREMENTS[k] for k in missing_fields})
                details = {'direction':slots.get('direction')}
                if op == 'adjust_vehicles':
                    details['class_optional'] = True
                    if 'vehicle_count' in missing_fields and slots.get('direction') == 'increase' and 'vehicle_class' not in slots:
                        missing_fields.append('vehicle_class')
                if 'vehicle_mix' in missing_fields:
                    counts = Counter(v.vclass for v in catalog.vehicles)
                    details['counts'] = {CLASS_NAMES.get(k,k):v for k,v in counts.items()}
                return ask(task, '车流操作参数', questions={k:REQUIREMENTS[k] for k in missing_fields},
                           details=details)
            options = demand_options(slots, op)
            model = DemandEdit(**sources, operation=op, **options)
            catalog = await checked_catalog(model, runtime)
            remember_sources(state)
            preview = await asyncio.to_thread(preview_edit, catalog, model.options())
        except SourceMismatch as exc:
            return await replace_source(self.manager, state, exc)
        except InsufficientVehicles as exc:
            logger.info('[车流减少] {}', exc)
            return ask(task, str(exc), slot='vehicle_count')
        except ValidationError as exc:
            issue = validation_issue(exc)
            issue['affected_fields'] = ['vehicle_count' if k=='count' else k for k in issue['affected_fields']]
            error = exc.errors(include_input=False)[0]
            if not error['loc']:
                return ask(task, str(error['ctx']['error']), validation=issue, slot='vehicle_class' if options.get('vehicle_class') == 'all' and options.get('direction') == 'increase' else 'end')
            field = error['loc'][0]
            label = {'interval':'统计间隔（秒）','begin':'起始时间','end':'结束时间','count':'增减车辆数量',
                     'percentage':'绕行百分比','factor':'缩放倍数','vehicle_mix':'车型比例'}.get(field,field)
            return ask(task, label, diagnostic='invalid_value', validation=issue, slot='vehicle_count' if field == 'count' else field)
        except ValueError as exc:
            logger.info('[车流参数] {}暂时不能执行，原因 {}', labels.get(op), exc)
            issue = validation_issue(exc)
            return ask(task, labels.get(op, key), diagnostic=str(exc), validation=issue,
                       slot=issue['affected_fields'][0] if issue else key)
        if op == 'reroute' and preview['failed_count']:
            limit = 100 * preview['feasible_count'] / preview['matched_count']
            logger.info('[绕行澄清] 目标 {} 辆，最多可绕行 {} 辆，等待选择新的目标。',
                        preview['attempted_count'], preview['feasible_count'])
            return ask(task, '绕行比例不高于可行上限', details={'limit': limit, 'attempted':preview['attempted_count'], 'feasible':preview['feasible_count']},
                       slot='percentage', items=[dict(
                           label=f"按可行上限绕行 {preview['feasible_count']} 辆（约 {limit:.2f}%）",
                           updates={'percentage': limit},
                       )])
        normalize_directory(slots)
        task.payload = model.model_dump(exclude={'source_file','demand_file'},exclude_none=True)
        if 'route_plan_sha256' in preview:
            task.payload['route_plan_sha256'] = preview['route_plan_sha256']
        if slots.get('output_dir'):
            task.payload['output_dir'] = slots['output_dir']
        task.review = {k: v for k, v in preview.items() if isinstance(v, (int, float))}
        logger.info('[车流预检] {}已通过输入和可行性检查，等待用户核对修改摘要。', labels[op])
        return ActionResult()


class SubmitDemandEdit:

    def __init__(self, manager):
        self.manager = manager

    async def run(self, state):
        task = state.active_task
        job = await self.manager.submit_demand_edit(
            state.user_id, confirmed_payload(state), task.action_request_id, state.current_session_id)
        obj = FocusedObject(type='job',id=job['id'],title='车流修改任务',
                            attributes={'network_id':job['network_id'],'status':job['status']})
        return ActionResult(object=obj)
