"""Check speech against the actual execution receipt, including terminal events."""
import re

from ..guidance import group
from .reviewer import review


_PRIVATE = re.compile(
    r'<\s*/?\s*(?:think|thinking|analysis|reasoning)(?=[\s>])|'
    r'\b(?:[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\b|'
    r'/skills/|\b(?:resource_id|source_demand|source_network|task_id)\b',
    re.I,
)


_COUNTS = {
    'vehicle_count': r'车辆总数(?:为|共|是)?[：:]? *([\d,]+) *辆',
    'matching_vehicles': r'(?:途经|经过|通过)[^。！？\n]{0,30}?(?:共|为|有|计|:|：) *([\d,]+) *辆',
    'connection_count': r'(?:总计|共有?|总数[为：:]?) *([\d,]+) *条(?:车道)?连接',
    'edge_count': r'道路总数(?:为|共|是)?[：:]? *([\d,]+) *条',
}


def inconsistent_count(text, receipt):
    plain = text.replace('**','').replace('\x60','')
    for field, value in (receipt.get('totals') or {}).items():
        if field not in _COUNTS:
            continue
        for raw in re.findall(_COUNTS[field], plain):
            number = raw.replace(',','')
            if number.isdecimal() and len(number) <= 15 and int(number) != value:
                return dict(field=field, reported=raw, verified=value)


async def check_draft(turn, text, shown):
    if not text.strip() or _PRIVATE.search(text):
        return 'non_public_answer'

    if re.search(r'!\[[^\]]*\]\(', text):
        return 'invalid_media'
    if not turn.terminal and not turn.committed:
        if turn.defer_resume and re.search(r'已(?:经)?(?:自动|为您|帮您)?恢复(?:了)?(?:原|之前|刚才|上次|任务)', text):
            return 'revise_response'
        if turn.transition and not turn.events and not turn.recovery.exhausted:
            return 'missing_transition'
        if 'cancelled' not in turn.events and re.search(
                r'(?:已(?:经)?(?:成功)?(?:帮[你您])?取消(?:了)?(?:当前|该|本次|这个)?(?:任务|操作)|任务已(?:经)?(?:被|成功)?取消)', text):
            return 'missing_transition'
    if turn.queried:
        mismatch = inconsistent_count(text, turn.receipt)
        if mismatch:
            turn.review_feedback = mismatch
            return 'revise_response'
    if turn.query_ready and not turn.recovery.exhausted:
        return 'missing_execution'
    if turn.ready and not turn.confirming and not turn.recovery.exhausted:
        return 'missing_confirmation'
    if not (turn.confirming or turn.committed or turn.terminal or turn.queried) and re.search(
        r'请(?:您)?确认(?:是否)?(?:开始|执行|生成|提交)|是否确认(?:开始|执行|生成|提交)', text
    ):
        return 'premature_confirmation'
    if turn.committed and turn.receipt.get('submitted'):
        # The queue receipt proves acceptance only. Never reissue a write to fix speech.
        if re.search(r'已(?:成功)?(?:完成|生成|保存|下载)|生成成功|可(?:直接|以)?下载文件',text):
            return 'revise_response'
        if re.search(r'未(?:成功)?提交|提交失败',text):
            return 'revise_response'
        return None
    task = None if turn.terminal else turn.state.active_task
    req = task.interaction if task else {}
    items = req.get('items', [])
    terminal = turn.terminal or turn.committed or turn.queried or turn.confirming
    format_issue = None
    if not terminal and not turn.recovery.exhausted:
        if task and turn.workspace.unique_source() and not turn.recovery.feedback and not turn.blocked_input:
            return 'missing_binding'
        if items and not shown and re.search(r'^\s*1[.、)）]', text, re.M):
            format_issue = 'use_ask_clarification'
        if not items and req and len(re.findall(r'^ *1[.、)）]', text, re.M)) > 1:
            return 'multiple_choice_groups'
    risk = (terminal or turn.recovery.exhausted or turn.recovery.feedback
            or not task and not turn.events and not turn.object
            or task and (turn.workspace.current_ids or not req or items and group(task) == 'operation'))
    if not risk:
        return format_issue
    result = await review(turn, 'response', draft=text, visible=[i['label'] for i in shown],
                          confirmed_snapshot=task.payload if turn.confirming else None,
                          queried=turn.queried, committed=turn.committed, confirming=turn.confirming,
                          receipt=turn.receipt, exhausted=turn.recovery.exhausted)
    if not result or result.verdict == 'accept':
        return format_issue
    if result.verdict == 'missing_task' and task:
        return format_issue
    if result.verdict == 'missing_binding' and not turn.files:
        # An attachment with no eligible role must remain unbound. A semantic
        # reviewer cannot turn a rejected file into a missing binding.
        if not turn.workspace.current_ids or (task and not any(
                rid not in turn.workspace.rejected and turn.workspace.candidates(rid)
                for rid in turn.workspace.current_ids)):
            return format_issue
    if terminal and (not result.evidence or result.verdict not in
                     ('unsupported_claim','scope_mismatch','parameter_mismatch')):
        return None
    turn.review_feedback = result.model_dump()
    return 'revise_response' if terminal or turn.recovery.exhausted else result.verdict
