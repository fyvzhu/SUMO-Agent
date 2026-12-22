"""Small, explicit view of state. Never serialize a TaskContext into a prompt."""

import re


def user_goal(state, references=None):
    from backend.infrastructure.logging import redact
    from backend.service.path_inputs import split_paths

    if not state.pending_turn:
        return ''
    text = state.pending_turn.user_message.text or ''
    _, _, residual = split_paths(text)
    def resource(match):
        if references is None:
            return '[已提供资源编号]'
        token = f'[资源{len(references)+1}]'
        references[token] = match.group()
        return token

    residual = re.sub(r'(?i)(?<![a-f0-9])[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(?![a-f0-9])',
                      resource, residual)
    return redact(residual).strip()[:6000]


def observation_key(task, tool):
    """Invalidate only evidence that depends on a changed input or file revision."""
    from hashlib import sha256
    import json
    from backend.agent.tools.inspection import NETWORK_FIELDS
    from backend.domain.demand_policy import FIELDS
    from backend.agent.tools.files import FILE_TOOLS
    if tool in FILE_TOOLS:
        from backend.domain.resources import active_files
        revisions = {role: (item['resource_id'], item['version'], item.get('sha256'))
                     for role, item in active_files(task)}
        inputs = {}
        if tool == 'inspect_files' and not task.slots.get('upload_id'):
            inputs['pending'] = task.slots.get('_upload_descriptor')
        elif tool == 'compare_file_versions':
            inputs['history'] = {role: task.file_history[role][-2:] for role in revisions}
        elif tool == 'check_file_compatibility':
            from backend.skill_runtime.traffic_models import TrafficRequest
            inputs = {k: task.slots.get(k) for k in TrafficRequest.model_fields if k != 'output_dir'}
        return sha256(json.dumps([task.task_id, revisions, inputs], sort_keys=True).encode()).hexdigest()
    fields = NETWORK_FIELDS.get(tool, FIELDS.get(tool, ()))
    inputs = {k: task.slots.get(k) for k in fields}
    roles = ['source_network']
    if tool not in NETWORK_FIELDS:
        roles.append('source_demand')
    if tool == 'preview_reroute':
        inputs.update(road_name=task.slots.get('road_name'), target=task.interaction.get('reroute_target'))
    refs = [(task.resources.get(role), task.slots.get(role.removeprefix('source_') + '_id')) for role in roles]
    return sha256(json.dumps([task.task_id, refs, inputs], sort_keys=True).encode()).hexdigest()


def remember(task, tool, text):
    import json
    from hashlib import sha256
    summary = text
    if len(text) > 4000:
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if isinstance(value, dict):
            summary = json.dumps({k: v[:10] if isinstance(v, list) else v for k,v in value.items()},
                                 ensure_ascii=False)
        summary = summary[:4000] + '（节选，核实细节需重新查询）'
    task.observations[tool] = dict(revision=observation_key(task, tool), text=summary,
                                   digest=sha256(text.encode()).hexdigest())


def facts(task):
    """Only current-task evidence. Never infer a new user's intent from an old file."""
    from backend.domain.resources import active_files
    descriptor = task.slots.get('_upload_descriptor') or {}
    verified = {k: item['text'] for k, item in task.observations.items()
                if observation_key(task, k) == item['revision']}
    return {
        'verified': verified,
        'output_mode': task.output_mode,
        'unbound': {k: descriptor.get(k) for k in ('name', 'available_modes', 'bbox', 'feature_count', 'crs')}
                   if descriptor and not task.slots.get('upload_id') else {},
        'files': {role: dict(version=item['version'], **item['profile'])
                  for role, item in active_files(task)},
        'resources': {role: ref['filename'] for role, ref in task.resources.items()},
        'pending': task.interaction.get('slot'),
    }
