"""Native function calling over the registered business tools. No skill documents or planner."""

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage, convert_to_messages
from langchain_core.utils.function_calling import convert_to_openai_tool

from backend.agent.context_builder import dumps, operation_names
from backend.agent.contracts import tools
from backend.agent.guidance import presentation
from backend.agent.harness import remember
from backend.agent.skill_discovery import SKILLS


async def run(model, turn, trace):
    session = turn.state.current_session()
    catalog = {s: operation_names(s) for s in SKILLS}
    prompt = (
        "你是 SUMO 助手，用中文回答，按用户原意调用业务工具。操作目录如下。先 select_task，"
        "再 update_task 或绑定附件，validate_task 核实条件。只读任务用 run_query。"
        "缺项时可向用户询问。写入前必须 request_confirmation 并向用户列出参数和位置，"
        "明确获得授权后调用 submit_task。只根据真实工具结果汇报。" + dumps(catalog)
    )
    current = dumps(
        turn.event
        | {
            "authorized": turn.approved,
            "output": turn.output_choice,
            "active": turn.state.active_task.slots if turn.state.active_task else {},
        }
    )
    messages = [
        SystemMessage(prompt),
        *convert_to_messages(session.checkpoint.get("messages", [])),
        HumanMessage(current),
    ]
    for _ in range(turn.recovery.MAX_CALLS + 1):
        turn.read.update(SKILLS)
        available = {k: v for k, v in tools(turn).items() if k not in ("resume_task", "suspend_task")}
        schemas = []
        for name, (schema, description) in available.items():
            tool = convert_to_openai_tool(schema)
            tool["function"].update(name=name, description=description.replace("已读技能", "业务类型"))
            schemas.append(tool)
        llm = model.bind_tools(schemas, parallel_tool_calls=False) if schemas else model
        answer = await llm.ainvoke(messages)
        if answer.invalid_tool_calls or len(answer.tool_calls) > 1:
            raise ValueError("invalid_tool_call")
        if not answer.tool_calls:
            if not answer.text.strip():
                raise ValueError("empty_answer")
            break
        (call,) = answer.tool_calls
        name = call["name"]
        trace.emit("tool", name=name)
        turn.save_inputs()
        try:
            if name not in available:
                raise ValueError("tool_unavailable")
            arg = available[name][0].model_validate(call["args"])
            if name == "ask_clarification":
                turn.presentation = presentation(turn.state.active_task, arg)
                answer = answer.model_copy(update={"content": arg.markdown, "tool_calls": []})
                break
            result = await turn.act(name, arg)
        except (ValueError, OSError) as exc:
            if turn.committed or name in ("submit_task", "cancel_task", "cancel_job"):
                raise
            turn.restore_inputs()
            result = dict(error=str(exc)[:450])
        messages.extend([answer, ToolMessage(content=dumps(result), tool_call_id=call["id"])])
    else:
        raise ValueError("tool_budget_exhausted")
    remember(session, current, answer.text)
    return answer
