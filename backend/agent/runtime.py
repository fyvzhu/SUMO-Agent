"""The sole model/tool loop and publisher of normal assistant messages."""
import asyncio
from hashlib import sha256
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage

from backend.domain.messages import BotMessage
from backend.infrastructure.llm import get_llm
from backend.infrastructure.logging import logger
from backend.domain.confirmation import prepare_confirmation
from backend.domain.interaction import ask
from backend.agent.tools.edit_preview import edit_preview
from backend.skill_runtime.registry import task_spec
from .context_builder import dumps
from .harness import invoke, remember
from .turn import Turn
from .recovery.progress import milestone
from .progress import Progress


class Agent:
    turn_type = Turn

    async def respond(self, turn, progress):
        return await invoke(self.model(), turn, progress)

    def __init__(self, llm=None):
        self.llm = llm

    def model(self):
        # The OpenAI async transport belongs to this engine's event loop.
        if self.llm is None:
            self.llm = get_llm()
        return self.llm

    async def _structured(self, inputs, schema, prompt):
        call = self.model().with_structured_output(schema, method='function_calling', strict=True)
        return await call.ainvoke([SystemMessage(prompt), HumanMessage(inputs['user_message'])])

    def publish(self, turn, answer):
        text = answer.text
        task = turn.state.active_task if not turn.terminal else None
        if (task and turn.confirming and task.review.get('transfer')
                and not ('MyLight' in text and '上传' in text and '路网' in text and '车流' in text)):
            text += '\n\n' + task.review['transfer']
        message = BotMessage(text=text, object=turn.object, chart=turn.chart,
                             visualization=turn.visualization)
        if task and not (turn.queried or turn.committed):
            if turn.confirming:
                prepare_confirmation(turn.state, task_spec(task.kind))
                ask(task, '', kind='confirm')
                message.visualization = edit_preview(turn.state)
            else:
                if not task.interaction or task.interaction.get('kind') == 'confirm':
                    turn.revoke()
                    ask(task, '')
                task.status = 'waiting_user'
            req = task.interaction
            if turn.presentation and turn.presentation[0] == req.get('id'):
                req['presented'] = turn.presentation[1]
            else:
                req.pop('presented', None)
            req.update(id=uuid4().hex, text=text)
            task.last_question = text
            message.interaction = {k: req[k] for k in ('kind','id','role','files') if req.get(k)}
            if turn.confirming and task.output_mode == 'custom':
                message.interaction['directory'] = task.slots['output_dir']
        if task:
            task.history = (task.history + [dict(user=turn.goal, answer=text, milestone=milestone(task))])[-20:]
            if turn.queried:
                turn.state.end_active_task()
        if turn.events:
            message.interaction = {**(message.interaction or {}), 'events':turn.events}
        digest = sha256(text.encode()).hexdigest()
        logger.bind(session_id=turn.state.current_session_id).info(
            '[Agent] origin=model event={} request={} action={} sha256={}',
            turn.event_id, answer.id, 'confirm' if turn.confirming else 'reply', digest)
        return message

    async def run(self, engine, state, terminal=None, *, notify=None):
        result = (terminal or {}).get('result') or {}
        if result.get('type') == 'experiment':
            # The job has already produced and checked this response. Never narrate it twice.
            info = result['metadata']['experiment']
            text = info['analysis']['chat']
            facts = {k:info[k] for k in ('primary','baseline','labels','summary','timing','scene','seeds','ranking','best_by_metric') if k in info}
            remember(state.current_session(), dumps({'experiment':facts}), text)
            return BotMessage(text=text)
        progress = Progress(notify)
        turn = self.turn_type(engine, state, terminal)
        try:
            if not terminal:
                try:
                    await turn.receive()
                except (ValueError, OSError) as exc:
                    turn.event['rejected'] = str(exc)
                    turn.blocked_input = True
                    if state.active_task:
                        turn.revoke()
            async with asyncio.timeout(180):
                message = self.publish(turn, await self.respond(turn, progress))
        except Exception as exc:
            if not terminal and state.active_task and not turn.committed:
                # No unseen confirmation may remain authoritative.
                turn.revoke()
            logger.bind(session_id=state.current_session_id).warning(
                '[Agent] event={} message_generation_failed={} committed={}',
                turn.event_id, type(exc).__name__, turn.committed)
            if not isinstance(exc, (ValueError, TimeoutError)):
                from traceback import extract_tb
                frame = extract_tb(exc.__traceback__)[-1]
                logger.error('[Agent] failure_at={} line={} function={}', frame.filename.split('\\')[-1], frame.lineno, frame.name)
            # Never turn a failed report into a retry of the original write.
            message = BotMessage(object=turn.object, interaction={'kind':'system_error',
                              'code':'response_unavailable', 'committed':turn.committed})
        message.progress = progress.finish()
        if message.progress:
            logger.bind(session_id=state.current_session_id).info(
                '[处理摘要] event={} steps={} elapsed_ms={}', turn.event_id,
                len(message.progress['steps']), message.progress['elapsed_ms'])
        return message
