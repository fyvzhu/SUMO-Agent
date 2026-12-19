"""Collect a pair once. Only server-confirmed edits enter the durable worker."""
import asyncio
from collections import Counter

from pydantic import ValidationError
from backend.domain.messages import BotMessage, FocusedObject
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.traffic_catalog import CLASS_NAMES
from backend.infrastructure.sumo.traffic_edit import InsufficientVehicles, preview_edit
from backend.infrastructure.sumo.demand_skills import checked_catalog, SourceMismatch
from backend.service.demand_sources import hydrate_sources, remember_sources
from backend.skill_runtime.demand_models import ADJUST_FIELDS, DemandEdit, DemandSources
from backend.task.action.base import Action, ActionResult
from backend.task.flow.confirmation import confirmed_payload
from backend.task.flow.demand_policy import EDIT, FIELDS, QUERY
from backend.task.flow.interaction import ask, choice_items
from backend.task.flow.output import normalize_directory

PROMPTS = {
    'road_name': '请提供道路名称或 Edge ID。',
    'vehicle_id': '请提供要查询的车辆 ID。',
    'junction_id': '请提供路口 ID，也可以一起说明进口方向。',
    'direction': '请选择车辆调整方式。',
    'vehicle_count': '请提供要{verb}的车辆数量（正整数）。',
    'begin': '请提供开始发车时间（秒），也可以一次提供起止时间，例如 600–1800 秒。',
    'end': '请提供结束发车时间（秒），须晚于开始发车时间。',
    'vehicle_class': '请提供要{verb}的车辆类别，例如乘用车、公交车、货车或自行车。',
    'origin': '请提供起点道路名称或 Edge ID。',
    'destination': '请提供终点道路名称或 Edge ID。',
    'factor': '请说明车流如何缩放，例如“增加30%”或“减少20%”。',
    'percentage': '希望经过该道路的车辆中有多少比例绕行？例如“50%”。',
    'vehicle_mix': '请提供目标车型比例，例如“乘用车70%、货车20%、公交车10%”。',
}
ALIASES = {'road_name':'road','vehicle_count':'count'}


def demand_options(slots, operation):
    return {ALIASES.get(k, k): slots[k] for k in FIELDS[operation] if k in slots}


async def query_demand(runtime, sources, operation, slots):
    result = await runtime.invoke('traffic-query-skill', {
        **sources, 'operation': operation, **demand_options(slots, operation),
    })
    return BotMessage(**result.metadata)


class PrepareDemand(Action):
    name = 'action_prepare_demand'

    def __init__(self, manager):
        self.manager = manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        slots = task.slots
        pending = await hydrate_sources(self.manager, state)
        if pending is not None:
            return pending
        source_text = (
            f"路网：{task.resources['source_network']['filename']}\n"
            f"车流：{task.resources['source_demand']['filename']}"
        )
        edit = task.flow_id == 'traffic_edit'
        key = 'traffic_edit_operation' if edit else 'traffic_query_action'
        labels = EDIT if edit else QUERY
        op = slots.get(key)
        fields = FIELDS[op] if op else ()
        required = ADJUST_FIELDS.get(op, fields)
        missing_fields = [k for k in required if k in PROMPTS and k not in slots]
        missing = missing_fields[0] if missing_fields else None
        options = {}
        ids = {k:slots[k] for k in ('network_id','demand_id')}
        runtime = self.manager.skill_runtime
        try:
            try:
                files = await self.manager.demand_files(state.user_id, state.current_session_id, ids)
            except (ValueError, OSError) as exc:
                raise SourceMismatch('所选路网或车流已变化或不可用，请核对文件。') from exc
            sources = {**ids, **files}
            if op and not edit and not missing:
                answer = await query_demand(runtime, sources, op, slots)
                remember_sources(state)
                # A read-only answer should not reopen a previous generation form.
                parent = state.paused_tasks[-1] if state.paused_tasks else None
                if parent and parent.flow_id == 'traffic_generation' and not parent.waiting_job:
                    parent.resume_on_request = True
                    logger.info('[任务挂起] 车流查询已完成，保留未完成的车流生成参数，等待用户主动恢复。')
                if slots.get('_paired_network'):
                    answer.text += '\n\n' + source_text
                return ActionResult(messages=[answer])
            if not op or missing:
                catalog = await checked_catalog(DemandSources(**sources), runtime)
                remember_sources(state)
                if not op:
                    if edit and slots.get('road_name') and 0 < slots.get('factor', 1) < 1:
                        target = round(100 * (1 - slots['factor']), 10)
                        return ask(task, source_text + f'\n希望该路段车流减少 {target:g}%，需要保留全网车辆总数吗？',
                                   slot=key, reroute_target=target, items=[
                                       dict(label='减少出行记录，全网车辆总数也减少', aliases=['减少车辆', '减少出行记录'],
                                            updates={key: 'scale_local'}),
                                       dict(label='保持车辆总数，尝试绕行', aliases=['绕行', '总数不变', '保持总数'],
                                            updates={key: 'reroute', 'percentage': target}),
                                   ])
                    items = choice_items(key,labels)
                    for item in items:
                        item['aliases'] = [item['label'].split('（')[0]]
                    question = '请选择车流修改操作：' if edit else '请选择车流查询内容：'
                    return ask(task, source_text + '\n路网与车流匹配校验通过。'+question, items=items, slot=key)
                verb = '减少' if slots.get('direction') == 'decrease' else '增加'
                prompt = PROMPTS[missing].format(verb=verb)
                if missing == 'direction':
                    items = choice_items('direction', {'increase':'增加车辆', 'decrease':'减少车辆'})
                    for item in items:
                        item['aliases'] = [item['label'][:2]]
                    return ask(task, prompt, slot=missing, items=items)
                if missing == 'vehicle_count' and op == 'adjust_vehicles' and 'vehicle_class' not in slots:
                    if verb == '增加':
                        prompt = '请提供要增加的车辆数量（正整数）和车型，比如：10 辆公交车。'
                    else:
                        prompt += '可同时指定车型，例如“10 辆公交车”。只填数量时，将从全部车型中随机抽取并减少车辆。'
                if missing == 'vehicle_class' and verb == '减少':
                    prompt += '不限制车型时，请回复“全部车型”。'
                if missing == 'vehicle_mix':
                    counts = Counter(v.vclass for v in catalog.vehicles)
                    parts = [f'{CLASS_NAMES.get(k,k)} {v}辆（{v/len(catalog.vehicles):.1%}）' for k,v in counts.items()]
                    prompt = f'当前共{len(catalog.vehicles)}辆车，'+'、'.join(parts)+'。\n'+prompt
                questions = {k: PROMPTS[k].format(verb=verb) for k in missing_fields}
                questions[missing] = prompt
                return ask(task, prompt, slot=missing, questions=questions)
            options = demand_options(slots, op)
            model = DemandEdit(**sources, operation=op, **options)
            catalog = await checked_catalog(model, runtime)
            remember_sources(state)
            preview = await asyncio.to_thread(preview_edit, catalog, model.options())
        except SourceMismatch as exc:
            slots['upload_role'] = 'source_demand'
            return await hydrate_sources(self.manager, state, reason=f'{exc} 可仅替换有问题的文件，已保留本次需求。')
        except InsufficientVehicles as exc:
            logger.info('[车流减少] {}', exc)
            return ask(task, str(exc), slot='vehicle_count')
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            if not error['loc']:
                return ask(task, str(error['ctx']['error']), slot='vehicle_class' if options.get('vehicle_class') == 'all' and options.get('direction') == 'increase' else 'end')
            field = error['loc'][0]
            label = {'interval':'统计间隔（秒）','begin':'起始时间','end':'结束时间','count':'增减车辆数量',
                     'percentage':'绕行百分比','factor':'缩放倍数','vehicle_mix':'车型比例'}.get(field,field)
            return ask(task, f'请核对{label}，并重新提供有效数值。', slot='vehicle_count' if field == 'count' else field)
        except ValueError as exc:
            logger.info('[车流参数] {}暂时不能执行，原因 {}', labels.get(op), exc)
            return ask(task, f'{exc} 请调整查询条件或修改要求，也可替换输入文件。', slot=key)
        if op == 'reroute' and preview['failed_count']:
            limit = 100 * preview['feasible_count'] / preview['matched_count']
            logger.info('[绕行澄清] 目标 {} 辆，最多可绕行 {} 辆，等待选择新的目标。',
                        preview['attempted_count'], preview['feasible_count'])
            return ask(task, preview['text'] + '\n可选择以下方案，或直接输入更低的绕行比例。',
                       slot='percentage', items=[dict(
                           label=f"按可行上限绕行 {preview['feasible_count']} 辆（约 {limit:.2f}%）",
                           aliases=['按可行上限', '使用可行上限'], updates={'percentage': limit},
                       )])
        normalize_directory(slots)
        task.payload = model.model_dump(exclude={'source_file','demand_file'},exclude_none=True)
        if 'route_plan_sha256' in preview:
            task.payload['route_plan_sha256'] = preview['route_plan_sha256']
        if slots.get('output_dir'):
            task.payload['output_dir'] = slots['output_dir']
        label = labels[op]
        if op in ADJUST_FIELDS:
            label = label.replace('增减', '增加' if slots['direction'] == 'increase' else '减少')
        task.summary = (
            '请确认车流修改参数：\n源路网：'+task.resources['source_network']['filename']+
            '\n源车流：'+task.resources['source_demand']['filename']+
            '\n修改内容：'+label+'\n'+preview['text']+'\n将生成新版本，保留原车流文件。')
        logger.info('[车流预检] {}已通过输入和可行性检查，等待用户核对修改摘要。', labels[op])
        return ActionResult()


class SubmitDemandEdit(Action):
    name = 'action_submit_demand_edit'

    def __init__(self, manager):
        self.manager = manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        job = await self.manager.submit_demand_edit(
            state.user_id, confirmed_payload(state), task.action_request_id, state.current_session_id)
        obj = FocusedObject(type='job',id=job['id'],title='车流修改任务',
                            attributes={'network_id':job['network_id'],'status':job['status']})
        return ActionResult(messages=[BotMessage(text='已提交车流修改任务，正在处理，请稍等。',object=obj)])
