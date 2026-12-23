"""Independent semantic review. No access to business tools or authorization."""
import asyncio
from backend.infrastructure.logging import logger
from backend.prompts.loader import review_prompt
from ..context_builder import dumps, project, operation_names
from .models import Review, Conflict


async def review(turn, stage, **facts):
    task = None if turn.terminal else turn.state.active_task
    data = dict(stage=stage, input=turn.event, active=project(task),
                previous=[] if task else turn.state.current_session().checkpoint.get('messages', [])[-4:],
                unbound=turn.workspace.current_ids, events=turn.events,
                eligible_roles={rid:turn.workspace.candidates(rid) for rid in turn.workspace.current_ids}
                               if task else {},
                operations=operation_names(task.skill) if task and task.skill else {},
                **facts)
    if 'resumed' in turn.events and turn.receipt.get('tool') and not turn.queried:
        data['completed_query'] = turn.receipt
    if facts.get('queried') or facts.get('confirming') or turn.terminal or turn.committed:
        # A completed observation is a closed fact. Don't ask the auditor to
        # infer execution from earlier dialogue or compare internal resource IDs.
        data = dict(stage='result', draft=facts['draft'], receipt=facts.get('receipt') or turn.event,
                    outcome='job_event' if turn.terminal else 'query_executed' if turn.queried
                    else 'awaiting_authorization' if turn.confirming else 'state_changed')
    stage = data['stage']
    log = logger.bind(session_id=turn.state.current_session_id)
    if stage == 'intent':
        log.debug('[意图复核] event={} trigger={}', turn.event_id, facts['trigger'])
    try:
        # Only this read-only check may retry a timeout. The turn deadline
        # still applies, and no query, write or authorization is replayed.
        attempts = 2 if stage == 'before_execution' else 1
        for attempt in range(attempts):
            try:
                async with asyncio.timeout(18):
                    result = await turn.engine.agent._structured(
                        {'user_message': dumps(data)}, Review, review_prompt(intent=stage == 'intent'))
                break
            except TimeoutError:
                if attempt + 1 == attempts:
                    raise
                log.warning('[复核] event={} stage={} 超时，仅重试只读复核', turn.event_id, stage)
        log.info('[复核] event={} stage={} verdict={} action={}', turn.event_id, stage,
                 result.verdict, result.recommended_action)
        return result
    except Exception as exc:
        log.warning('[复核] event={} stage={} unavailable={}', turn.event_id, stage, type(exc).__name__)
        return None


async def before_execution(turn, task, op):
    if task.kind not in ('traffic_edit','network_edit') and op not in (
            'connections','road_details','lane_details','search_roads','edge_usage','turn_ratio'):
        return
    decision = await review(turn, 'before_execution', proposed=task.payload or task.slots,
                            preview=task.review)
    if decision is None:
        if task.kind.endswith('_edit'):
            raise Conflict('review_unavailable', [], [], 'stop')
        return
    if decision.verdict in {'ambiguous_intent', 'ambiguous_resource'} and decision.evidence:
        raise Conflict(decision.verdict, decision.affected_fields, decision.evidence, 'clarify_user')
    # Only explicit intent conflicts are reviewable here. Existence, aliases,
    # attachment binding and authorization are owned by the domain validators.
    if decision.verdict not in {'wrong_operation','wrong_skill','scope_mismatch','parameter_mismatch',
                                 'conflicting_information'} or not decision.evidence:
        return
    if decision.verdict in {'scope_mismatch','parameter_mismatch'} and decision.affected_fields:
        fields = {k.rsplit('.',1)[-1] for k in decision.affected_fields}
        if (op == 'edge_usage' and fields <= {'edge_ids', 'road_name'}
                and task.constraints.get('edge_ids')
                and task.constraints['edge_ids'] == task.slots.get('road_name')):
            # This read-only demand query accepts an exact Edge ID in road_name.
            return
        if fields <= {'network_id','demand_id','source_network','source_demand'}:
            return
    raise Conflict(decision.verdict, decision.affected_fields, decision.evidence,
                   decision.recommended_action if decision.recommended_action != 'accept' else 'repair_parameters')
