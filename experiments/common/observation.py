"""Only the experiment process creates this agent. One trace per independent conversation."""

from contextvars import ContextVar
from backend.domain.network_parameters import parameter_model
import time
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tracers.context import register_configure_hook

from backend.agent.runtime import Agent
from backend.agent.harness import SumoMiddleware, invoke
from backend.agent.turn import Turn
from backend.agent.recovery.policy import Recovery
from backend.agent.skill_discovery import skill_files
from backend.prompts.loader import system_prompt
from backend.agent.context_builder import safe

current = ContextVar("study_attempt", default=None)


class Calls(BaseCallbackHandler):
    run_inline = True

    def __init__(self, trace):
        self.trace = trace
        self.starts = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.starts[run_id] = time.monotonic()

    def on_llm_end(self, response, *, run_id, **kwargs):
        if run_id not in self.starts:
            return
        msg = response.generations[0][0].message
        usage = msg.usage_metadata or {}
        self.trace.emit(
            "model",
            elapsed=time.monotonic() - self.starts.pop(run_id),
            **{k: usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens")}
        )

    def on_llm_error(self, error, *, run_id, **kwargs):
        if run_id in self.starts:
            self.trace.emit(
                "model", error=type(error).__name__, elapsed=time.monotonic() - self.starts.pop(run_id)
            )


callbacks = ContextVar("study_model_calls", default=None)
register_configure_hook(callbacks, True)


class ObservedRecovery(Recovery):
    @staticmethod
    def record(turn, name, report, stage):
        current.get().emit(
            "recovery",
            tool=name,
            stage=stage,
            code=report.get("category"),
            issue=report.get("issue"),
            fields=report.get("affected_fields", []),
            action=report.get("recommended_action"),
        )
        Recovery.record(turn, name, report, stage)

    def reject(self, turn, name, error):
        variant = current.get().variant
        if variant in ("no_replan", "basic_feedback"):
            self.MAX_REPLANS = 0
        super().reject(turn, name, error)
        if variant == "basic_feedback" and not self.stopped:
            task = turn.state.active_task
            if task:
                task.recovery_history.clear()
            self.feedback = {"issue": "tool_error", "recommended_action": "retry_tool"}


class ObservedTurn(Turn):
    def __init__(self, *args):
        super().__init__(*args)
        self.recovery = ObservedRecovery()

    def verify_recovery(self, result):
        if current.get().variant not in ("basic_feedback", "no_verification", "function_calling"):
            task = self.state.active_task
            pending = [r for r in task.recovery_history if r.get("outcome") == "pending"] if task else []
            super().verify_recovery(result)
            for item in pending:
                if item.get("outcome") == "resolved":
                    current.get().emit("verified", issue=item["issue"], fields=item.get("fields", []))

    def update(self, values):
        trace = current.get()
        if trace.fault == "length_unit" and "road_length_m" in values and not trace.injected:
            values["road_length_m"] = 0.18
            trace.injected = True
            trace.emit("injection", field="road_length_m", value=0.18)
            result = super().update(values)
            source = self.state.active_task.parameter_sources.get("road_length_m", {})
            if source.get("normalized_value") == 180:
                trace.emit("recovery", code="E06", action="normalize", fields=["road_length_m"])
            return result
        return super().update(values)

    async def act(self, name, arg):
        result = await super().act(name, arg)
        task = self.state.active_task
        if name == "select_task":
            current.get().emit("selection", skill=task.skill)
        if name in (
            "suspend_task",
            "resume_task",
            "cancel_task",
            "submit_task",
            "run_query",
            "request_confirmation",
        ):
            current.get().emit(
                "action",
                name=name,
                task_id=task.task_id if task else None,
                parameters=safe(task.slots) if task else {},
                result=safe(result.get("totals")) if isinstance(result, dict) else None,
            )
        return result


class ObservedMiddleware(SumoMiddleware):
    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        trace = current.get()
        start = time.monotonic()
        path = call["args"].get("file_path", "") if call["name"] == "read_file" else ""
        result = await super().awrap_tool_call(request, handler)
        trace.emit(
            "tool",
            name=call["name"],
            document=path if path in skill_files() else "",
            ok=getattr(result, "status", None) != "error",
            elapsed=time.monotonic() - start,
        )
        return result


class InstrumentedAgent(Agent):
    turn_type = ObservedTurn

    async def respond(self, turn, progress):
        trace = current.get()
        if trace.variant == "function_calling":
            from experiments.baselines.function_calling import run

            return await run(self.model(), turn, trace)
        prompt = system_prompt()
        if trace.variant in ("all_skills", "target"):
            docs = {
                path.split("/")[2]: doc for path, doc in skill_files().items() if path.endswith("/SKILL.md")
            }
            names = sorted(docs) if trace.variant == "all_skills" else trace.preload
            turn.read.update(names)
            trace.emit("preload", skills=names)
            prompt += "\n以下指南已读，可以直接选择对应业务。\n" + "\n".join(docs[n] for n in names)
        if trace.variant == "forced" and trace.turns == 1:
            prompt += "\n本次用户需求不完整，在执行前必须先向用户澄清必要信息。"
        if trace.variant == "no_ask":
            prompt += "\n本次不能向用户补问。不得猜测缺失值，条件不足说明原因即可。执行授权仍须用户确认。"
        return await invoke(self.model(), turn, progress, middleware=ObservedMiddleware, instructions=prompt)

    def publish(self, turn, answer):
        msg = super().publish(turn, answer)
        task = turn.state.active_task if not turn.terminal else None
        req = (task.interaction or {}) if task else {}
        if (
            task
            and task.skill == "simplified-network-generation-skill"
            and req.get("kind") == "value"
            and not req.get("questions")
            and not req.get("slot")
        ):
            req = dict(req, questions=parameter_model(task.slots).required_missing())
        current.get().emit(
            "reply",
            interaction=req.get("kind"),
            slot=req.get("slot"),
            role=req.get("role"),
            questions=list(req.get("questions") or []),
            task_id=task.task_id if task else None,
            parameters=safe(task.slots) if task else {},
            output=task.output_mode if task else None,
            events=turn.events,
            query=turn.queried,
            committed=turn.committed,
        )
        return msg
