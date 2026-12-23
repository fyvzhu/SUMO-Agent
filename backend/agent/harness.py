"""Expose SUMO capabilities to one turn-local Deep Agent. Never mount host files."""
import asyncio
from hashlib import sha256

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from deepagents.backends.utils import create_file_data
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer

from pydantic import ValidationError

from backend.infrastructure.logging import logger
from .progress import Activity, action_title, outcome
from backend.domain.output_choice import directory_choice
from backend.prompts.loader import system_prompt, replanning_prompt
from .context_builder import context, dumps, safe, terminal_facts
from .contracts import tools
from .guidance import presentation
from .verification.response import check_draft
from .skill_discovery import skill_files


class SumoMiddleware(AgentMiddleware):
    """Refresh schemas after observations and enforce the same limits at execution."""

    def __init__(self, turn):
        self.turn = turn
        self.lock = asyncio.Lock()
        self.allowed = {}
        self.pending_plan = None
        self.log = logger.bind(session_id=turn.state.current_session_id)

    async def awrap_model_call(self, request, handler):
        turn = self.turn
        self.allowed = {} if turn.recovery.exhausted else tools(turn)
        exposed = [tool for tool in request.tools if getattr(tool, 'name', '') in
                   ('read_file', 'write_todos')] if self.allowed else []
        for name, (schema, description) in self.allowed.items():
            tool = convert_to_openai_tool(schema)
            tool['function'].update(name=name, description=description)
            exposed.append(tool)
        # Keep native skill descriptions and examples, refresh only the facts.
        system = request.system_message
        blocks = system.content if isinstance(system.content, list) else [system.content]
        facts = terminal_facts(turn.event) if turn.terminal else context(turn)
        # A standalone directory selection and a signed approval are explicit user
        # actions. Require the model to record them before claiming any progress.
        task = turn.state.active_task
        choice = None
        if turn.correction and 'validate_task' in self.allowed and not turn.recovery.calls:
            choice = 'validate_task'
        if 'set_output' in self.allowed and not turn.blocked_input:
            mode = directory_choice(turn.text, standalone=True)
            if mode and task.output_mode != mode:
                choice = 'set_output'
        if 'submit_task' in self.allowed:
            choice = 'submit_task'
        if 'request_confirmation' in self.allowed:
            choice = 'request_confirmation'
        if 'choose_option' in self.allowed and not turn.recovery.feedback:
            choice = 'choose_option'
        if turn.transition in self.allowed and not turn.events:
            choice = turn.transition
        if turn.recovery.feedback and turn.recovery.feedback.get('recommended_action') == 'replan':
            choice = 'write_todos' if self.allowed else None
            blocks = [*blocks, {'type':'text','text':replanning_prompt()}]
        if 'resumed' in turn.events and task and task.skill:
            blocks = [*blocks, {'type':'text','text':skill_files()[f'/skills/{task.skill}/SKILL.md']}]
        if turn.terminal and (turn.event.get('result') or {}).get('type') == 'experiment':
            blocks = [*blocks, {'type':'text','text':skill_files()['/skills/simulation-report-skill/SKILL.md']}]
        instructions = [*blocks, {'type': 'text', 'text': facts}]
        for attempt in range(3):
            response = await handler(request.override(
                tool_choice=choice, tools=exposed,
                system_message=system.model_copy(update={'content': instructions}),
                model_settings={**request.model_settings, 'parallel_tool_calls': False} if exposed else request.model_settings,
            ))
            message = response.result[0]
            calls = message.tool_calls
            shown = None
            if (not self.allowed and calls) or message.invalid_tool_calls:
                # Never let a hallucinated tool after a receipt consume the
                # valid confirmation, or turn it into an implicit approval.
                reason = 'unexpected_tool'
            elif calls and not any(c['name'] == 'ask_clarification' for c in calls):
                return response
            elif calls:
                try:
                    if len(calls) != 1 or 'ask_clarification' not in self.allowed:
                        raise ValueError('choices_not_available')
                    args = self.allowed['ask_clarification'][0].model_validate(calls[0]['args'])
                    shown = presentation(task, args)
                    message = AIMessage(content=args.markdown, id=message.id)
                except ValueError as exc:
                    reason = 'invalid_choice_schema' if isinstance(exc, ValidationError) else str(exc)
                    if task and task.interaction.get('items') and reason == 'choice_count_mismatch':
                        # A model may be answering a narrower question than a stale menu.
                        # Re-assess the operation before forcing another rendering of it.
                        draft = calls[0]['args'].get('markdown')
                        if isinstance(draft, str):
                            conflict = await check_draft(turn, draft, [])
                            if conflict == 'wrong_operation':
                                reason = conflict
                else:
                    reason = await check_draft(turn, message.text, shown[1])
            else:
                reason = await check_draft(turn, message.text, [])
            if not reason:
                if shown and task:
                    task.interaction['reason'] = args.reason
                turn.presentation = shown
                response.result[0] = message
                return response
            self.log.warning('[回复复核] event={} attempt={} reason={}', turn.event_id, attempt + 1, reason)
            if reason == 'missing_transition' and turn.transition in self.allowed:
                choice = turn.transition
            elif reason == 'missing_execution' and 'run_query' in self.allowed:
                choice = 'run_query'
            elif reason in ('missing_confirmation','premature_confirmation') and 'validate_task' in self.allowed:
                choice = 'request_confirmation' if turn.ready else 'validate_task'
            elif (reason == 'wrong_operation' and 'select_task' in self.allowed
                  and turn.review_feedback and turn.review_feedback.get('evidence')
                  and len(turn.review_feedback.get('candidate_operations', [])) == 1):
                # Re-open selection after a contradicted menu. The model still chooses the method.
                choice = 'select_task'
            elif reason in {'missing_task', 'wrong_skill', 'wrong_operation', 'missing_binding',
                            'ambiguous_intent', 'ambiguous_resource', 'conflicting_information'}:
                # Keep the legal tool set. The agent may need a different guide or more evidence.
                choice = None
            elif reason in {'use_ask_clarification', 'incomplete_options', 'invalid_choice_schema',
                            'choice_count_mismatch', 'choice_label_or_order_mismatch',
                            'missing_or_duplicate_choices'} and 'ask_clarification' in self.allowed:
                choice = 'ask_clarification'
            guidance = {
                'unexpected_tool': '当前只需依据已有事实回答。待确认快照请用户核对，不能自行确认或再调用工具。',
                'experiment_summary': '实验结果卡已给出精确数字，用一段不带数字和表格的文字解释策略差异和适用限制。',
                'invalid_media': '仅输出 Markdown 正文，图表和地图由已经核实的界面数据展示，不编造图片链接。',
                'revise_response': '只修正与事实不符的内容。保留有效结论，不重复调用执行工具。',
                'premature_confirmation': '尚无可授权快照，先核验实际缺口。',
                'missing_execution': '只读查询已就绪，获取真实查询结果，无需用户授权。',
                'multiple_choice_groups': '只询问当前校验缺项，使用无序列表，不引入后续目录选择。',
                'non_public_answer': '移除内部编号、角色键、工具路径与思考标签。只提供可公开的解释。',
                'missing_transition': '只有本轮工具成功并核实状态后才能宣称任务已取消或恢复。操作无法完成时说明限制。',
                'missing_binding': '本轮有未处理的来源，先校验绑定情况。',
                'missing_task': '先阅读对应技能、保存任务并核验，即使尚无文件。',
                'choice_count_mismatch': '检查操作是否选对；编号数要与登记的 labels 数量一致，每项单独一行。若原文已指定方式，直接改选该操作再校验。',
                'wrong_operation': '核实原文和最新修正，再选择仍符合目标的方法。',
                'wrong_skill': '核对用户所需产物，读取合适的指南并纠正原选择。不要为错误草稿另建挂起任务。',
                'ambiguous_intent': '比较会改变结果的解释，只澄清尚不确定的关键差别。',
                'ambiguous_resource': '先核实资源用途与版本，无法唯一确定时请用户选择。',
            }.get(reason, '按当前事实修正。展示选项用 ask_clarification，保持名称、数量和顺序一致。')
            instructions.append({'type': 'text', 'text': dumps(dict(correction=reason, guidance=guidance, report=turn.review_feedback))})
        raise ValueError('draft_review_failed')

    async def awrap_tool_call(self, request, handler):
        async with self.lock:
            turn = self.turn
            state = turn.state
            call = request.tool_call
            name = call['name']
            self.log.info('[DeepAgents] event={} tool={} call={}', turn.event_id, name, call['id'])
            emit = get_stream_writer()
            title = action_title(call)
            emit(Activity(title, 'active'))
            turn.save_inputs()
            try:
                if turn.recovery.exhausted or not tools(turn):
                    raise ValueError('final_response_required')
                turn.recovery.check(turn, name, call['args'])
                if name == 'read_file':
                    path = call['args'].get('file_path', '')
                    if path not in skill_files():
                        raise ValueError('unknown_skill_document')
                    skill = path.split('/')[2]
                    if not path.endswith('/SKILL.md') and skill not in turn.read:
                        raise ValueError('read_skill_before_reference')
                    result = await handler(request)
                    if result.status == 'success' and path.endswith('/SKILL.md'):
                        turn.read.add(skill)
                    emit(Activity(title, 'done' if result.status == 'success' else 'failed'))
                    return result
                if name == 'write_todos':
                    result = await handler(request)
                    if hasattr(result, 'update') and isinstance(result.update, dict) and 'todos' in result.update:
                        if state.active_task:
                            state.active_task.plan = result.update['todos']
                        else:
                            self.pending_plan = result.update['todos']
                    emit(Activity(title, 'done' if getattr(result, 'status', None) != 'error' else 'failed'))
                    return result
                if name not in self.allowed or name not in tools(turn):
                    raise ValueError('tool_not_available')
                arg = self.allowed[name][0].model_validate(call['args'])
                result = await turn.act(name, arg)
                if name == 'select_task' and self.pending_plan is not None:
                    state.active_task.plan = self.pending_plan
                    self.pending_plan = None
                if turn.committed or turn.confirming:
                    turn.receipt = result
                emit(outcome(title, name, result, state.active_task))
                if name in {'set_output','update_task','bind_resource','choose_option'}:
                    result = dict(state=result, validated=False, instruction='调用 validate_task 核实条件后再询问或请求授权')
                return ToolMessage(content=dumps(result), name=name, tool_call_id=call['id'])
            except (ValueError, OSError) as exc:
                emit(Activity(title, 'failed', '操作未通过校验'))
                if name == 'bind_resource':
                    rid = call['args'].get('resource_id')
                    if rid in turn.workspace.entries:
                        turn.workspace.rejected.add(rid)
                if not turn.committed:
                    turn.restore_inputs()
                turn.recovery.reject(turn, name, exc)
                if turn.recovery.feedback['recommended_action'] == 'replan':
                    emit(Activity('重新评估任务计划', 'attention', '当前方案没有取得进展'))
                reason = exc.errors(include_input=False, include_url=False) if isinstance(exc, ValidationError) else str(exc)
                error = dumps(dict(**turn.recovery.feedback, reason=str(reason)[:450]))
                self.log.warning('[DeepAgents] event={} rejected={}', turn.event_id, turn.recovery.feedback['issue'])
                return ToolMessage(content=error, name=name, tool_call_id=call['id'], status='error')


async def invoke(model, turn, progress):
    state = turn.state
    session = state.current_session()
    graph = create_deep_agent(
        model=model, backend=StateBackend(), skills=['/skills/'],
        system_prompt=system_prompt(),
        middleware=[TodoListMiddleware(), SumoMiddleware(turn)],
        checkpointer=InMemorySaver(),
    )
    thread = sha256(f'{state.user_id}/{session.session_id}'.encode()).hexdigest()
    config = {'configurable': {'thread_id': thread}, 'recursion_limit': 256}
    history = session.checkpoint.get('messages', [])
    # Task context already includes its own recent turns. Keep unrelated replies out
    # of the live graph, without removing them from the user's session history.
    prior = [] if state.active_task or turn.terminal or turn.transition == 'resume_task' else history
    current = (terminal_facts(turn.event) if turn.terminal else
               dumps(turn.event) if turn.event.get('attachments') or not turn.goal else safe(turn.goal))
    pinned = sorted(turn.read)
    if turn.files or turn.event.get('attachments'):
        pinned.append('file-analysis-skill')
    if state.paused_tasks:
        pinned.append('task-orchestration-skill')
    inputs = dict(pinned_skills=pinned, messages=[*prior, HumanMessage(current)],
                  files={path: create_file_data(text) for path, text in skill_files().items()},
                  todos=state.active_task.plan if state.active_task else [])
    # Keep model deltas, tool arguments and private state inside the graph.
    async for event in graph.astream(inputs, config, stream_mode='custom'):
        progress.record(event)
    snapshot = (await graph.aget_state(config)).values
    answer = snapshot['messages'][-1]
    if not isinstance(answer, AIMessage) or answer.tool_calls or answer.invalid_tool_calls or not answer.text.strip():
        raise ValueError('missing_model_answer')
    # Persist only public dialogue and the task's plan at the transaction boundary.
    # Do not carry tool calls, raw file contents or execution authority across turns.
    session.checkpoint = {'messages': [*history[-14:], {'role':'user', 'content':current},
                                       {'role':'assistant', 'content':safe(answer.text)}]}
    return answer
