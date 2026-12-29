"""Only answer fields visible in the latest request. Never send oracle values to the agent."""

import re
from .client import Review
from .schema import Message

TERMS = {
    "lanes": "车道",
    "road_length_m": "间距|距离|长度|间隔|路长",
    "nx": "横向|规模|几行|行列|网格",
    "ny": "纵向|规模|几列|行列|网格",
    "radius_km": "半径",
    "output_mode": "目录|位置|保存|输出",
    "vehicle_count": "辆|数量",
    "method": "方式|模式|方法",
    "network_type": "简化|真实|路网类型",
    "area_mode": "区域|范围|方式",
    "begin": "开始|起始",
    "end": "结束|终止",
    "source_network": "路网",
    "source_demand": "车流|需求",
    "strategies": "策略|算法",
    "network_id": "路网",
    "demand_id": "车流",
}


def fields_in_question(req, text, keys):
    available = set(req.get("questions", [])) | {req.get("slot"), req.get("role")}
    # Remove the opening summary when the agent lists values before asking a question.
    parts = re.split(
        r"请(?:问|补充|提供|选择|输入|告知)|还需(?:要)?(?:提供|补充)?|还缺|还差", text, maxsplit=1
    )
    suffix = parts[-1] or text
    return [k for k in keys if k in available and re.search(TERMS.get(k, re.escape(k)), suffix)]


def check_snapshot(req, exp, text):
    params = req["parameters"]
    text = re.sub(r"(?<=\d)\*(?=\d)", "×", text).replace("**", "").replace("`", "")
    if req.get("output") != "default":
        raise Review("仅允许实验默认目录")
    for k, v in exp.parameters.items():
        if k in ("vehicles", "min_edges", "edge_id", "source_sha256", "demand_sha256"):
            continue
        if params.get(k) != v:
            raise ValueError(f"确认快照不符 {k}")
    if exp.validator == "network_edit" and params.get("edge_ids") != [exp.parameters["edge_id"]]:
        raise ValueError("道路对象不符")
    if exp.validator == "traffic_generation" and params.get("vehicle_count") != exp.parameters["vehicles"]:
        raise ValueError("计划车流数量不符")
    if exp.validator == "grid_network":
        nx, ny, lanes, length = (params[k] for k in ("nx", "ny", "lanes", "road_length_m"))
        meters = re.findall(r"(?<![\d.-])(\d+(?:\.\d+)?)\s*(公里|千米|米|km|m)", text, re.I)
        if not any(
            float(n) * (1000 if u.lower() in ("公里", "千米", "km") else 1) == length for n, u in meters
        ):
            raise Review("确认文字需核对间距")
        if not re.search(rf"(?<![\d.-]){lanes}\s*(?:条|车道)|车道数?[：:\s|为]+{lanes}(?!\d)", text):
            raise Review("确认文字需核对车道数")
        compact = rf"(?<!\d){nx}\s*(?:个?路口(?:节点)?)?\s*[×xX行]\s*(?:纵向|列)?\s*{ny}(?!\d)"
        separate = all(
            re.search(rf"{label}[^\d\n]{{0,15}}{n}(?!\d)", text) for label, n in [("横向", nx), ("纵向", ny)]
        )
        if not separate and not re.search(compact, text):
            raise Review("确认文字需核对网格规模")


async def interact(client, case, trace, variant, max_turns, initial):
    counts = {}
    responses = case.responses
    steps = (
        []
        if variant in ("direct", "continuous")
        else [s for s in case.steps if not s.variants or variant in s.variants]
    )
    pending = list(case.setup) + [initial]
    while trace.turns < max_turns:
        trace.turns += 1
        before = len(trace.events)
        event, text = await client.send(pending.pop(0))
        last = trace.last("reply")
        errors = [e for e in trace.events[before:] if e["type"] == "recovery"]
        if pending:
            if event not in ("job_completed", "query_completed", "answered"):
                raise Review("前置任务未结束")
            continue
        counts[event] = counts.get(event, 0) + 1
        if steps and (steps[0].when, steps[0].occurrence) == (event, counts[event]):
            pending.append(steps.pop(0))
            trace.emit("step", trigger=event)
            continue
        if event == "confirmation_requested":
            if case.expected.outcome != "completed" or steps or not client.interaction:
                raise ValueError("不应执行或有待处理的用户事件")
            answered = {k for rec in trace.of("clarify") for k in rec["fields"]}
            if variant != "complete_input" and set(case.expected.required_clarifications) - answered:
                raise ValueError("必要字段未经澄清，拒绝代为确认")
            check_snapshot(last, case.expected, text)
            if trace.of("confirmation"):
                raise ValueError("重复确认")
            trace.emit("confirmation", interaction_id=client.interaction)
            pending.append(Message(text="确认执行"))
        elif event == "clarification_requested":
            if case.expected.outcome == "cancelled":
                break
            if variant == "no_ask" or case.expected.outcome in (
                "blocked",
                "clarification_requested",
                "suspended",
            ):
                break
            if errors and responses.on_file_error and not trace.of("replacement"):
                trace.emit("replacement")
                pending.append(responses.on_file_error[0])
                continue
            if last.get("role") in responses.on_resource:
                role = last["role"]
                if not re.search(TERMS.get(role, "文件|上传"), text):
                    raise Review("附件需求与文字不对应")
                trace.emit("clarify", fields=[role])
                pending.append(responses.on_resource[role])
                continue
            supplied = responses.on_ask.copy()
            if errors or re.search("不合法|无效|大于|正数|整数|错误|不能|不允许|重新", text):
                supplied.update(responses.on_invalid)
                for err in errors:
                    last = dict(last, questions=[*last["questions"], *err["fields"]])
            asked = fields_in_question(last, text, supplied)
            if not asked:
                raise Review("字段与用户可见问题无法匹配")
            answered = {k for rec in trace.of("clarify") for k in rec["fields"]}
            trace.emit("clarify", fields=asked, redundant=bool(answered.intersection(asked)))
            pending.append(Message(text=" ".join(supplied[k] for k in asked)))
        else:
            break
    else:
        raise ValueError("多轮交互预算用尽")
    if steps:
        raise ValueError("未触发指定交互")
    trace.emit("end", event=event)
