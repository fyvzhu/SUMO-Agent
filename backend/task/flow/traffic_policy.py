"""Traffic collection, mergeable resource roles and explicit confirmation."""
from pydantic import TypeAdapter
from backend.skill_runtime.traffic_models import TrafficRequest
from .parameters import explicit_confirmation
from .network_policy import invalidate_confirmation

class TrafficPolicy:
    def validate_updates(self,state,updates):
        fields=set(TrafficRequest.model_fields)|{'network_reference','selection_index','user_confirmation','upload_role'}
        if set(updates)-fields:raise ValueError('未知车流参数')
        result={}
        for key,value in updates.items():
            if key in {'user_confirmation','selection_index'}:annotation=bool if key=='user_confirmation' else int
            elif key in {'network_reference','upload_role'}:annotation=str
            else:annotation=TrafficRequest.model_fields[key].annotation
            result[key]=TypeAdapter(annotation).validate_python(value,strict=True)
        if 'upload_role' in result:
            from backend.skill_runtime.traffic_models import ROLES
            if result['upload_role'] not in ROLES:raise ValueError('未知上传文件角色')
        return result

    def apply_updates(self,state,flow,updates,processor,flows):
        updates=self.validate_updates(state,updates);updates.pop('user_confirmation',None);updates.pop('source_sha256',None)
        task=state.active_task
        if 'inputs' in updates:
            if task.slots.get('upload_role') in updates['inputs']:task.slots.pop('upload_role',None)
            updates['inputs']={**task.slots.get('inputs',{}),**updates['inputs']}
        if updates.get('method') and updates['method']!=task.slots.get('method'):
            task.slots.pop('_choices',None)
        task.slots.update(updates);task.slots.pop('_traffic_ready',None);task.slots.pop('_traffic_payload',None)
        task.slots.pop('_next_upload_role',None);invalidate_confirmation(task);task.step_id='prepare'
        if state.active_system_task and state.active_system_task.flow_id=='system_collect_information':state.end_active_system_task()

    def handles_turn(self,state):
        task=state.active_task
        if not task or not state.pending_turn:return False
        text=(state.pending_turn.user_message.text or '').strip()
        if task.step_id=='confirm' and explicit_confirmation(text) is not None:
            if task.summary_turn_id!=state.pending_turn.user_message.message_id:
                task.slots['user_confirmation']=explicit_confirmation(text)
                if state.active_system_task:state.end_active_system_task()
            return True
        if text in {'轻','轻度','中','中等','中度','重','重度'}:
            task.slots['_menu_update']={'traffic_level':{'轻':'light','轻度':'light','中':'medium','中等':'medium','中度':'medium','重':'heavy','重度':'heavy'}[text]};return True
        if text.isdigit() and task.slots.get('_choices'):
            task.slots['_menu_update']={'selection_index':int(text)};return True
        return False

    def on_output_updates(self,state):invalidate_confirmation(state.active_task)
    def on_resume(self,state,flow):
        invalidate_confirmation(state.active_task);state.active_task.step_id='prepare';state.active_task.slots.pop('_traffic_ready',None)
