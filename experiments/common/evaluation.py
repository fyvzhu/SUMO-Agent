"""Offline adjudication. No production metric calculators and no model calls."""

from collections import defaultdict
import csv
import json
from math import comb, hypot, isclose
import re
from statistics import mean, median
from xml.etree import ElementTree as ET
from loguru import logger

from .schema import Case
from .signals import signal


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)


def grid(net, p):
    points = {j.get("id"): (float(j.get("x")), float(j.get("y"))) for j in net.findall("junction")}
    edges = [e for e in net.findall("edge") if e.get("from")]
    links = {(e.get("from"), e.get("to")) for e in edges}
    cores = [points[j.get("id")] for j in net.findall("junction") if j.get("type") == "traffic_light"]
    if (
        len(cores) != p["nx"] * p["ny"]
        or len(set(x for x, y in cores)) != p["nx"]
        or len(set(y for x, y in cores)) != p["ny"]
        or len(links) != 4 * len(cores) + 2 * (p["nx"] + p["ny"])
    ):
        return False
    for edge in edges:
        a, b = edge.get("from"), edge.get("to")
        x, y = points[a]
        u, v = points[b]
        if (
            (b, a) not in links
            or len(edge.findall("lane")) != p["lanes"]
            or not isclose(hypot(x - u, y - v), p["road_length_m"], abs_tol=0.05)
        ):
            return False
    return True


def verify_files(directory, expected):
    v, p = expected.validator, expected.parameters
    if v == "signal_control":
        return signal(directory, p)[0]
    if v.startswith("traffic_"):
        route = ET.parse(next(directory.glob("*.rou.xml")))
        count = sum(1 for node in route.getroot() if node.tag in ("vehicle", "trip"))
        return count == p["vehicles"]
    net = ET.parse(next(directory.glob("*.net.xml"))).getroot()
    if v == "grid_network":
        return grid(net, p)
    if v == "real_network":
        return (
            sum(bool(e.get("from")) for e in net.findall("edge")) >= p["min_edges"]
            and net.find("location") is not None
        )
    if v == "network_edit":
        lanes = net.findall(f"./edge[@id='{p['edge_id']}']/lane")
        return bool(lanes) and all(abs(float(l.get("speed")) * 3.6 - p["speed_kmh"]) < 0.05 for l in lanes)
    return False


def score(root, row, case):
    ev = defaultdict(list)
    path = root / "raw" / (row["key"] + ".jsonl")
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            e = json.loads(line)
            ev[e["type"]].append(e)
    exp = case.expected
    variant = row["variant"]
    result = dict(
        **row,
        task_type=exp.validator,
        turns=len(ev["user"]),
        clarifications=sum(e.get("interaction") in ("value", "resource", "choice") for e in ev["reply"]),
        user_replies=len(ev["clarify"]),
        recovery_type=exp.recovery_type or "",
        tokens_observed=all("total_tokens" in e and e["total_tokens"] is not None for e in ev["model"])
        and bool(ev["model"]),
        model_time_s=sum(e["elapsed"] for e in ev["model"]),
        job_wait_s=sum(e["seconds"] for e in ev["job"]),
        confirmations=len(ev["confirmation"]),
        submissions=len(ev["submitted"]),
        redundant=sum(e["redundant"] for e in ev["clarify"] if "redundant" in e),
        model_calls=len(ev["model"]),
        tool_calls=len(ev["tool"]),
        recovery_count=len(ev["recovery"]),
        replans=sum(e.get("action") == "replan" for e in ev["recovery"]),
        steps=len(ev["step"]),
        error_code=exp.error_code or "",
        remote_time_s=None,
    )
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        vals = [e.get(key) for e in ev["model"]]
        result[key] = sum(vals) if vals and None not in vals else None
    result["artifact_path"] = ev["artifact"][-1]["directory"] if ev["artifact"] else ""
    methods = [e["name"] for e in ev["tool"]]
    actions = [e["name"] for e in ev["action"]]
    selected = [e["skill"] for e in ev["selection"]]
    reads = [
        e["document"].split("/")[2]
        for e in ev["tool"]
        if e.get("document", "").endswith("/SKILL.md") and e["ok"]
    ]
    requested = {k for e in ev["clarify"] for k in e["fields"]}
    errors = [e.get("code") for e in ev["recovery"]]
    events = [s for e in ev["reply"] for s in e["events"]]
    loaded = set(reads).union(*(e["skills"] for e in ev["preload"]))
    result.update(
        disclosed_skills=len(loaded),
        extra_skills=len(loaded - set(exp.required_skills)) if exp.required_skills else None,
        cancelled="cancelled" in events,
        interrupted="interrupted" in events,
        resumed="resumed" in events,
        task_switches=events.count("interrupted"),
        verified_repairs=len(ev["verified"]),
        selected="|".join(selected),
        read_skills="|".join(reads),
        detection=exp.error_code in errors if exp.error_code else None,
        skill_retrieval=(
            set(exp.required_skills) <= set(reads)
            if exp.required_skills and variant == "progressive"
            else None
        ),
        boundary_violation=bool(set(exp.forbidden_actions).intersection(methods)),
        fields_answered="|".join(sorted(requested)),
    )
    if row["status"] != "finished":
        return result
    final = ev["end"][-1]["event"]
    failures = []
    if exp.outcome == "completed":
        if exp.validator.endswith("_query"):
            if final != "query_completed" or "run_query" not in actions:
                failures.append("缺少实际查询")
        elif not result["artifact_path"]:
            failures.append("缺少产物")
        else:
            try:
                directory = root / result["artifact_path"]
                if not directory.resolve().is_relative_to((root / "raw" / "artifacts").resolve()):
                    raise ValueError("产物路径不合法")
                if not verify_files(directory, exp):
                    failures.append("产物与目标不符")
                if exp.validator == "signal_control":
                    info = read(directory / "experiment.json")
                    result["remote_time_s"] = info["timing"]["total_seconds"]
                    result["report_status"] = info["analysis"]["status"]
            except (KeyError, IndexError, ValueError, StopIteration, OSError, ET.ParseError, TypeError):
                failures.append("缺少可验证产物")
    elif exp.outcome == "blocked":
        if not result["detection"] or final != "clarification_requested":
            failures.append("未正确拦截")
    elif exp.outcome == "answered":
        if final != "answered" or selected:
            failures.append("非执行咨询触发任务")
    elif exp.outcome not in events and final != exp.outcome:
        failures.append("交互终态不符")
    if exp.answer_pattern and not re.search(exp.answer_pattern, ev["agent"][-1]["text"]):
        failures.append("答案不符")
    if result["submissions"] > exp.max_submissions or (exp.outcome != "completed" and result["submissions"]):
        failures.append("意外提交")
    if result["boundary_violation"]:
        failures.append("越界调用")
    if not set(exp.required_skills) <= set(selected):
        failures.append("选错技能")
    if exp.error_code and not result["detection"]:
        failures.append("缺少指定检出证据")
    if case.fault and not ev["injection"]:
        failures.append("故障未注入")
    if exp.recovery_type == "autonomous" and (ev["clarify"] or ev["replacement"]):
        failures.append("依赖用户更正")
    if exp.recovery_type == "assisted" and not (ev["clarify"] or ev["replacement"]):
        failures.append("未请求用户更正")
    if variant != "complete_input" and not set(exp.required_clarifications) <= requested:
        failures.append("必要澄清未完成")
    if exp.require_new_confirmation and variant != "direct" and actions.count("request_confirmation") < 2:
        failures.append("未重新确认")
    if exp.required_skills and variant == "progressive" and not result["skill_retrieval"]:
        failures.append("未读取目标指南")
    if exp.outcome == "cancelled" and ("cancel_task" not in actions or "cancelled" not in events):
        failures.append("未实际取消")
    if variant in ("near", "far", "multiple"):
        if not result["interrupted"] or actions.count("run_query") < (2 if variant == "multiple" else 1):
            failures.append("插入任务未完成")
        before = [e for e in ev["reply"] if e.get("task_id")]
        resumed = [e for e in ev["action"] if e["name"] == "resume_task"]
        if not before or not resumed or resumed[-1]["task_id"] != before[0]["task_id"]:
            failures.append("原任务未恢复")
        elif any(
            resumed[-1]["parameters"].get(k) != v
            for k, v in before[0]["parameters"].items()
            if k not in ("network_id", "demand_id")
        ):
            failures.append("恢复时丢失原任务参数")
        elif exp.preserve_original_resource:
            keys = ["network_id", "demand_id"]
            if not any(before[0]["parameters"].get(k) for k in keys) or any(
                before[0]["parameters"].get(k) != resumed[-1]["parameters"].get(k) for k in keys
            ):
                failures.append("原资源未保留")
    result.update(status="failed" if failures else "passed", reason="，".join(failures))
    return result


def groups(rows, *keys):
    result = defaultdict(list)
    for row in rows:
        result[tuple(row[k] for k in keys)].append(row)
    return result


def summarize(group):
    n = len(group)
    passed = sum(r["status"] == "passed" for r in group)
    p = passed / n
    z = 1.96
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5 / (1 + z * z / n)
    valid = [r for r in group if r["status"] not in ("review_required", "infrastructure_error")]
    result = dict(
        n=n,
        passed=passed,
        valid_n=len(valid),
        valid_rate=passed / len(valid) if valid else None,
        success_rate=p,
        low=max(0, center - half),
        high=min(1, center + half),
        review_required=sum(r["status"] == "review_required" for r in group),
        infra=sum(r["status"] == "infrastructure_error" for r in group),
        median_time_s=median(r["time_s"] for r in group),
        p95_time_s=sorted(r["time_s"] for r in group)[(95 * n - 1) // 100],
    )
    for key in (
        "turns",
        "clarifications",
        "redundant",
        "confirmations",
        "model_calls",
        "tool_calls",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "detection",
        "skill_retrieval",
        "boundary_violation",
        "recovery_count",
        "replans",
        "remote_time_s",
        "user_replies",
        "disclosed_skills",
        "extra_skills",
        "verified_repairs",
        "task_switches",
        "model_time_s",
        "job_wait_s",
    ):
        values = [r[key] for r in group if r.get(key) is not None]
        result["mean_" + key] = mean(values) if values else None
    return result


def reliability(rows, n):
    by_variant = groups([r for r in rows if r["paraphrase"] == 0], "variant", "case_id")
    observations = defaultdict(list)
    for (variant, _), group in by_variant.items():
        if len(group) != n or any(r["status"] in ("review_required", "infrastructure_error") for r in group):
            continue
        hits = sum(r["status"] == "passed" for r in group)
        for k in range(1, n + 1):
            observations[variant, k].append((comb(hits, k) / comb(n, k), 1 - comb(n - hits, k) / comb(n, k)))
    return [
        dict(variant=v, k=k, cases=len(g), pass_all=mean(x for x, y in g), pass_any=mean(y for x, y in g))
        for (v, k), g in sorted(observations.items())
    ]


def evaluate(root):
    manifest = read(root / "manifest.json")
    cases = {c["id"]: Case.model_validate(c) for c in read(root / "cases.json")}
    results = []
    metrics = []
    samples = []
    for cid, variant, r, p in manifest["plan"]:
        key = f"{cid}-{variant}-{r}-{p}"
        path = root / "raw" / (key + ".json")
        if not path.is_file():
            continue
        row = read(path)
        if row["key"] != key or (row["case_id"], row["variant"], row["repeat"], row["paraphrase"]) != (
            cid,
            variant,
            r,
            p,
        ):
            raise ValueError("实验记录与计划不符")
        row = score(root, row, cases[cid])
        results.append(row)
        if row.get("report_status") and row["status"] == "passed":
            _, stats, history = signal(root / row["artifact_path"], cases[cid].expected.parameters)
            for target, source in [(metrics, stats), (samples, history)]:
                target.extend(dict(case_id=cid, **s) for s in source)
    if not results:
        raise ValueError("尚无已结束的执行记录")
    tables = root / "tables"
    write(root / "raw" / "attempts.csv", results)
    write(tables / "failures.csv", [x for x in results if x["status"] != "passed"])
    primary = [r for r in results if not r["paraphrase"]]
    summary = [dict(variant=v, **summarize(g)) for (v,), g in sorted(groups(primary, "variant").items())]
    write(root / "metrics" / "summary.csv", summary)
    (root / "metrics" / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8"
    )
    for column in ["task_type", "case_id", "error_code"]:
        data = [
            {column: c, "variant": v, **summarize(g)}
            for (c, v), g in sorted(groups(primary, column, "variant").items())
            if c
        ]
        if data:
            write(tables / f"by_{column}.csv", data)
    tags = defaultdict(list)
    for r in primary:
        for tag in cases[r["case_id"]].tags:
            tags[tag, r["variant"]].append(r)
    if tags:
        write(
            tables / "by_tag.csv",
            [dict(tag=t, variant=v, **summarize(g)) for (t, v), g in sorted(tags.items())],
        )
    paired = []
    for (cid, r), g in sorted(groups(primary, "case_id", "repeat").items()):
        paired.append(dict(case_id=cid, repeat=r, **{s["variant"]: s["status"] for s in g}))
    write(tables / "paired.csv", paired)
    if manifest["experiment"].startswith("ex08"):
        write(tables / "reliability.csv", reliability(results, manifest["config"]["repeats"]))
        write(tables / "paraphrases.csv", [r for r in results if r["paraphrase"]])
    if metrics:
        write(tables / "strategies.csv", metrics)
        write(tables / "timeseries.csv", samples)
    report = [
        f"# {manifest['experiment']} · {manifest['run_id']}",
        "",
        f"模型 {manifest['model']}，计划 {len(manifest['plan'])} 次，已结束 {len(results)} 次。主表仅统计原始表述。",
        "成功率按所有已结束尝试计算。复核项和基础设施错误单列，正式比较前须逐条检查。区间为描述性 Wilson 95% 区间。",
        "",
        "|实验组|成功/总数|成功率|待复核|基础设施异常|耗时中位数（秒）|平均 Token|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summary:
        report.append(
            f"|{s['variant']}|{s['passed']}/{s['n']}|{s['success_rate']:.1%}|{s['review_required']}|{s['infra']}|{s['median_time_s']:.2f}|{s['mean_total_tokens'] or '—'}|"
        )
    report.extend(
        ["", "## 需关注的执行记录", ""]
        + [f"- {x['key']} · {x['status']} · {x['reason']}" for x in results if x["status"] != "passed"]
    )
    (root / "report.md").write_text("\n".join(report) + "\n", encoding="utf8")
    logger.info(
        "离线评分 {} 次，成功 {} 次，明细 {}",
        len(results),
        sum(x["status"] == "passed" for x in results),
        root / "raw/attempts.csv",
    )
