"""Version-bound read-only preview descriptors; never authorizes an edit."""
def edit_preview(state):
    task=state.active_task
    if not task or task.status!='waiting_approval':return None
    payload=task.payload
    if not payload:return None
    if task.kind == 'traffic_edit' and payload.get('route_plan_sha256'):
        title = '预览绕行前后路线' if payload['operation'] == 'reroute' else '预览指定 OD 路线'
        return dict(network_id=payload['network_id'], operation='traffic_routes',
                    task_id=task.task_id, plan_fingerprint=task.summary_fingerprint,
                    expected_source_sha256=payload['source_sha256'], title=title, stage='planned')
    if task.kind != 'network_edit':return None
    new=payload.get('new_edge',{})
    connections=payload.get('connections',[])
    edges=payload.get('edge_ids',[]) or payload.get('crop_edge_ids',[]) or list({v for c in connections for v in (c['from_edge'],c['to_edge'])})
    return {'network_id':task.slots['network_id'],'operation':'edit_target',
        'task_id':task.task_id,'plan_fingerprint':task.summary_fingerprint,
        'expected_source_sha256':payload['source_sha256'],'edge_ids':edges,
        'junction_ids':[v for v in (new.get('from_junction'),new.get('to_junction')) if v],
        'lane_ids':payload.get('lane_ids',[]),'plan':{k:v for k,v in payload.items() if k not in {'source_sha256','vehicle_classes','output_dir'}},
        'title':'查看修改目标与计划','stage':'planned'}
