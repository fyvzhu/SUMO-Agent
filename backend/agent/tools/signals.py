import asyncio
from pathlib import Path
from xml.etree import ElementTree as ET
from pydantic import ValidationError

from backend.domain.confirmation import confirmed_payload
from backend.domain.interaction import ActionResult, ask, choice_items
from backend.domain.messages import FocusedObject
from backend.domain.output_choice import normalize_directory
from backend.infrastructure.sumo.signals.controllers import REGISTRY
from backend.service.demand_sources import hydrate_sources, remember_sources
from backend.skill_runtime.signal_models import Experiment, Preview, EXPERIMENT


def check_files(files):
    if not ET.parse(files['source_file']).findall('tlLogic'):
        return 'source_network', '该路网没有信号灯，请提供信号控制路网或生成简化路网'
    if not files.get('stops_file') and b'busStop=' in Path(files['demand_file']).read_bytes():
        return 'stops', '车流引用公交站，请补充对应站点 .add.xml'
    return None


class PrepareScenario:
    def __init__(self, manager):
        self.manager = manager

    async def run(self, state):
        task = state.active_task
        slots = task.slots
        comparing = task.kind == EXPERIMENT
        if comparing and not slots.get('strategies'):
            return ask(task,'选择至少两种不同策略，可回复多个编号、名称、全部或委托推荐',
                       slot='strategies',items=[dict(label=v.label,updates={'strategies':[k]}) for k,v in REGISTRY.items()])
        pending = await hydrate_sources(self.manager,state)
        if pending is not None:
            return pending
        if not comparing and not slots.get('display_mode'):
            return ask(task,'仿真显示模式',slot='display_mode',items=choice_items(
                'display_mode',{'standard':'标准模式','real_world':'真实世界模式'}))
        cls = Experiment if comparing else Preview
        data = {k:slots[k] for k in cls.model_fields if k in slots}
        if 'stops' in task.resources:
            data['stops_id'] = task.resources['stops']['resource_id']
        files = await self.manager.scenario_files(state.user_id,state.current_session_id,data)
        try:
            model = cls.model_validate({**data,**files})
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            key = error['loc'][0] if error['loc'] else ('end' if '结束' in error['msg'] else
                    'seeds' if '种子' in error['msg'] else 'baseline')
            return ask(task,'请修正信号实验参数',diagnostic=error['msg'],slot=key)
        if comparing:
            missing = await asyncio.to_thread(check_files,files)
            if missing:
                role, label = missing
                return ask(task,label,role=role)
        remember_sources(state)
        normalize_directory(slots)
        task.payload = model.model_dump(exclude={'source_file','demand_file','stops_file','poly_file'},exclude_none=True)
        if comparing:
            if slots.get('output_dir'):
                task.payload['output_dir'] = slots['output_dir']
            task.review = dict(runs=len(model.seeds)*len(model.strategies), replay_seed=model.seeds[0])
        return ActionResult()


class RunScenario:
    def __init__(self, manager):
        self.manager = manager

    async def run(self, state):
        owner, sid = state.user_id,state.current_session_id
        task = state.active_task
        if task.kind != EXPERIMENT:
            files = await self.manager.scenario_files(owner,sid,task.payload)
            result = await self.manager.skill_runtime.invoke(task.skill,{**task.payload,**files})
            return ActionResult(**result.metadata)
        payload = dict(confirmed_payload(state))
        await self.manager.scenario_files(owner,sid,payload)
        payload.update(network_type='experiment',parent_network_id=payload['network_id'])
        job = await self.manager.submit_network(owner,payload,task.action_request_id,session_id=sid)
        return ActionResult(object=FocusedObject(type='job',id=job['id'],title='信号控制策略对比',
                            attributes={'network_id':job['network_id'],'status':job['status']}))
