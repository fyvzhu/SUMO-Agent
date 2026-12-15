"""Task-local collection and server confirmation for query/edit flows."""
from backend.task.flow.network_policy import invalidate_confirmation
from backend.task.flow.parameters import explicit_confirmation

FIELDS = {'network_id','network_reference','network_name','query_action','edit_operation','road_name','edge_ids','lane_ids',
    'center_lon','center_lat','radius_m','junction_id','road_names','other_network_id',
    'speed_kmh','num_lanes','allow','disallow','keep_edge_ids','crop_edge_ids','crop_bbox',
    'connections_json','new_edge_json','selection_index','reference_location','scope_all',
    'user_confirmation','limit','offset','output_dir'}


class OperationsPolicy:
    def validate_updates(self, state, updates):
        if set(updates) - FIELDS:
            raise ValueError('Unknown network operation parameter')
        from backend.skill_runtime.query_models import QueryRequest
        from pydantic import TypeAdapter
        annotations = {**QueryRequest.__annotations__, 'speed_kmh':float, 'num_lanes':int,
            'selection_index':int,'scope_all':bool,'allow':list[str],'disallow':list[str],
            'keep_edge_ids':list[str],'crop_edge_ids':list[str],'crop_bbox':list[float],
            'user_confirmation':bool}
        result = {}
        for key, value in updates.items():
            if key in annotations:
                result[key] = TypeAdapter(annotations[key]).validate_python(value, strict=True)
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f'{key} must be nonempty text')
            else:
                result[key] = value.strip()
        return result

    def apply_updates(self, state, flow, updates, processor, flows):
        updates = self.validate_updates(state, updates)
        updates.pop('user_confirmation', None)
        if not updates:
            return
        task = state.active_task
        import json
        for key in ('new_edge_json','connections_json'):
            if key in updates and task.slots.get(key):
                try:
                    prior=json.loads(task.slots[key]);new=json.loads(updates[key])
                    if isinstance(prior,dict) and isinstance(new,dict):
                        updates[key]=json.dumps({**prior,**new},ensure_ascii=False)
                    elif isinstance(prior,list) and isinstance(new,list) and len(prior)==len(new) and all(isinstance(v,dict) for v in prior+new):
                        updates[key]=json.dumps([{**a,**b} for a,b in zip(prior,new)],ensure_ascii=False)
                except (ValueError,TypeError):
                    pass
        # Changing a name/source discards resolved choices, never retain stale Edge IDs.
        previous_source=task.slots.get('network_reference') or task.slots.get('network_id') or task.slots.get('network_name')
        aliases=set(task.slots.get('_network_aliases',[]))
        if previous_source:aliases.add(previous_source)
        source_changed=bool(previous_source and any(key in updates and updates[key] not in aliases
            for key in ('network_id','network_reference','network_name')))
        target_changed=any(key in updates and updates[key]!=task.slots.get(key)
            for key in ('road_name','reference_location','center_lon','center_lat','radius_m'))
        if source_changed or target_changed:
            keys=('edge_ids','lane_ids','selection_index','_choices','_chosen_ids')
            if source_changed:
                keys+=('keep_edge_ids','crop_edge_ids','connections_json','new_edge_json','junction_id')
            for key in keys:
                if key not in updates:
                    task.slots.pop(key, None)
            if 'scope_all' not in updates:
                task.slots.pop('scope_all',None)
        task.slots.update(updates)
        task.slots.pop('_operation_ready', None)
        task.slots.pop('_edit_payload', None)
        invalidate_confirmation(task)
        task.step_id = 'prepare'
        if state.active_system_task and state.active_system_task.flow_id=='system_collect_information':
            state.end_active_system_task()

    def on_output_updates(self, state):
        invalidate_confirmation(state.active_task)

    def on_resume(self,state,flow):
        invalidate_confirmation(state.active_task)
        state.active_task.slots.pop('_operation_ready',None)
        state.active_task.step_id='prepare'

    def handles_turn(self, state):
        task = state.active_task
        if not task or not state.pending_turn:
            return False
        text = (state.pending_turn.user_message.text or '').strip()
        if task.step_id == 'confirm' and explicit_confirmation(text) is not None:
            if task.summary_turn_id != state.pending_turn.user_message.message_id:
                task.slots['user_confirmation'] = explicit_confirmation(text)
            return True
        if text.isdigit() and task.slots.get('_choices'):
            task.slots['_menu_update'] = {'selection_index':int(text)}
            return True
        return False
