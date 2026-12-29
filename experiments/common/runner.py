"""CLI and durable attempt scheduler. No backend imports on dry-run or offline analysis."""

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
from pathlib import Path
import random
import re
import subprocess
import time
from uuid import uuid4

import httpx
from loguru import logger
from .schema import attachment, bundle, load, Message
from contextlib import contextmanager
import os


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def digest(folder, cases, config):
    sha = hashlib.sha256(config.model_dump_json().encode())
    for case in cases:
        sha.update(case.model_dump_json().encode())
        for msg in case.messages():
            for f in msg.files:
                sha.update(attachment(folder, f).read_bytes())
    for base in ("backend", "experiments"):
        for path in sorted(Path(base).rglob("*")):
            if (
                "outputs" not in path.parts
                and path.suffix in (".py", ".jinja2", ".md")
                and path.is_file()
                and "log" not in path.parts
            ):
                sha.update(str(path).encode())
                sha.update(path.read_bytes())
    return sha.hexdigest()


class Trace:
    def __init__(self, root, key, case, variant):
        self.root, self.key, self.variant = root, key, variant
        self.events = []
        self.start = time.monotonic()
        self.turns = 0
        self.validator = case.expected.validator
        self.fault = case.fault
        self.injected = False
        self.preload = case.expected.required_skills if variant == "target" else []

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]

    def last(self, kind):
        return next((e for e in reversed(self.events) if e["type"] == kind), {})

    def emit(self, kind, **values):
        from backend.infrastructure.logging import redact

        if "text" in values:
            values["text"] = redact(values["text"])
        event = dict(type=kind, at_s=time.monotonic() - self.start, **values)
        self.events.append(event)
        with (self.root / "raw" / f"{self.key}.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        if kind in (
            "agent",
            "user",
            "step",
            "submitted",
            "recovery",
            "verified",
            "job",
            "notification",
            "clarify",
            "confirmation",
        ):
            logger.info("[{}] {} {}", self.key, kind, str(event.get("text", values))[:250])


async def attempt(env, folder, root, cfg, case, variant, repeat, paraphrase, key):
    from .client import Client, Review
    from .observation import callbacks, current, Calls
    from .user_simulator import interact
    from backend.infrastructure.logging import redact

    trace = Trace(root, key, case, variant)
    tok = current.set(trace)
    cb = callbacks.set(Calls(trace))

    async def heartbeat():
        while True:
            await asyncio.sleep(cfg.heartbeat_seconds)
            logger.info(
                "[{}] 等待中 {:.1f}s 已调用模型 {} 次",
                key,
                time.monotonic() - trace.start,
                len(trace.of("model")),
            )

    heart = asyncio.create_task(heartbeat())
    body = case.full_input if variant in ("complete_input", "direct") else case.input
    if paraphrase:
        body = Message(text=case.paraphrases[paraphrase - 1], files=body.files)
    status, reason = "finished", ""
    client = Client(*env[:2], folder, trace)
    try:
        async with asyncio.timeout(cfg.case_timeout_seconds):
            await client.open()
            await interact(client, case, trace, variant, cfg.max_turns, body)
    except Review as exc:
        status, reason = "review_required", str(exc)
    except TimeoutError:
        status, reason = "timeout", "超过用例时限"
    except (httpx.HTTPError, ConnectionError) as exc:
        status, reason = "infrastructure_error", type(exc).__name__
    except ValueError as exc:
        status, reason = "failed", redact(str(exc))[:280]
        if (
            trace.last("model")
            .get("error", "")
            .endswith(
                (
                    "APIConnectionError",
                    "RateLimitError",
                    "AuthenticationError",
                    "APITimeoutError",
                    "PermissionDeniedError",
                    "InternalServerError",
                )
            )
        ):
            status = "infrastructure_error"
            reason = trace.last("model")["error"]
    finally:
        heart.cancel()
        await asyncio.gather(heart, return_exceptions=True)
        current.reset(tok)
        callbacks.reset(cb)
        await client.close_pending()
    row = dict(
        case_id=case.id,
        variant=variant,
        repeat=repeat,
        paraphrase=paraphrase,
        key=key,
        status=status,
        reason=reason,
        time_s=time.monotonic() - trace.start,
    )
    write_json(root / "raw" / f"{key}.json", row)
    return row


async def execute(folder, root, manifest, cfg, cases, plan):
    from .environment import environment

    cases = {c.id: c for c in cases}
    async with environment(root, folder.name.startswith("ex06")) as env:
        logger.add(
            root / "logs" / "experiment.log",
            filter=lambda r: (r["name"] or "").startswith("experiments."),
            encoding="utf8",
            diagnose=False,
            backtrace=False,
        )
        if manifest.get("model", env[2].llm_model) != env[2].llm_model:
            raise ValueError("恢复时模型已经变化")
        manifest.pop("end", None)
        manifest.update(model=env[2].llm_model, temperature=0, status="running")
        write_json(root / "manifest.json", manifest)
        logger.info("模型 {}，共 {} 次，实验编号 {}", manifest["model"], len(plan), root.name)
        done = 0
        stop = False
        lock = asyncio.Semaphore(cfg.concurrency)

        async def one(item):
            nonlocal done, stop
            async with lock:
                if stop:
                    return
                cid, variant, repeat, p = item
                key = f"{cid}-{variant}-{repeat}-{p}"
                raw = root / "raw"
                if (raw / f"{key}.json").exists():
                    done += 1
                    return
                events = raw / f"{key}.jsonl"
                if events.exists():
                    old = events.read_text(encoding="utf8")
                    if any(
                        json.loads(line)["type"] in ("submitted", "confirmation") for line in old.splitlines()
                    ):
                        raise ValueError(f"{key} 已授权或提交，中断状态须人工核实，禁止重复执行")
                    events.rename(raw / f"{key}.interrupted-{uuid4().hex[:8]}.jsonl")
                case = cases[cid]
                logger.info("[开始] {} {}", key, case.name)
                row = await attempt(env, folder, root, cfg, case, variant, repeat, p, key)
                from .evaluation import score

                result = score(root, row, case)
                done += 1
                logger.info(
                    "[进度 {}/{}] {} {} {} {:.2f}s",
                    done,
                    len(plan),
                    key,
                    result["status"],
                    result["reason"],
                    row["time_s"],
                )
                if not cfg.continue_on_failure and result["status"] != "passed":
                    stop = True

        async with asyncio.TaskGroup() as group:
            for item in plan:
                group.create_task(one(item))
        manifest.update(status="finished" if done == len(plan) else "partial", end=datetime.now().isoformat())
        write_json(root / "manifest.json", manifest)


@contextmanager
def exclusive(root):
    """An OS lock is automatically released if the process is killed."""
    with (root / ".lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("此批次已有运行进程") from exc
        yield


def main(folder, mode):
    parser = argparse.ArgumentParser(description=folder.name)
    if mode != "run":
        parser.add_argument("--run-id", required=True)
        args = parser.parse_args()
        root = run_path(folder, args.run_id)
        with exclusive(root):
            if mode == "evaluate":
                from .evaluation import evaluate

                evaluate(root)
            else:
                from .plotting import plot

                plot(root)
        return
    for option in ["ids", "tags", "files", "variant"]:
        parser.add_argument("--" + option, nargs="+")
    for option in ["repeats", "concurrency"]:
        parser.add_argument("--" + option, type=int)
    parser.add_argument("--resume")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--schema", action="store_true")
    args = parser.parse_args()
    number = int(folder.name[2:4])
    if args.schema:
        write_json(folder / "cases.schema.json", bundle(number).model_json_schema())
        return
    try:
        cfg, cases = load(folder, args)
    except (OSError, ValueError) as exc:
        logger.error("用例或配置错误 {}", exc)
        parser.exit(2)
    plan = [
        [c.id, v, r, p]
        for c in cases
        for v in cfg.variants
        if (v != "direct" or c.full_input) and (v != "target" or c.expected.required_skills)
        for r in range(1, cfg.repeats + 1)
        for p in range(1 + len(c.paraphrases))
        if not p or r == 1
    ]
    if not plan:
        raise ValueError("无可比较的任务组合")
    if cfg.shuffle:
        random.Random(cfg.random_seed).shuffle(plan)
    logger.info(
        "{} 校验通过，{} 个用例，{} 次执行，分组 {}", folder.name, len(cases), len(plan), cfg.variants
    )
    if args.dry_run:
        return
    if not Path("backend/api/app.py").is_file():
        raise ValueError("请从 SUMO Agent 项目根目录启动")
    root = run_path(folder, args.resume or datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:5])
    fingerprint = digest(folder, cases, cfg)
    if args.resume:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf8"))
        if manifest["fingerprint"] != fingerprint or manifest["plan"] != plan:
            raise ValueError("代码、输入、实验配置或计划已变更，请创建新批次")
        if all((root / "raw" / f"{c}-{v}-{r}-{p}.json").is_file() for c, v, r, p in plan):
            logger.info("全部用例已有结果，仅离线分析")
            with exclusive(root):
                return analyze(root)
    else:
        (root / "raw").mkdir(parents=True)
        (root / "logs").mkdir()
        rev = subprocess.run(["git", "rev-parse", "HEAD"], text=True, capture_output=True)
        manifest = dict(
            run_id=root.name,
            experiment=folder.name,
            start=datetime.now().isoformat(),
            fingerprint=fingerprint,
            git_commit=rev.stdout.strip(),
            config=cfg.model_dump(),
            plan=plan,
            status="created",
        )
        write_json(root / "manifest.json", manifest)
        write_json(root / "cases.json", [c.model_dump() for c in cases])
    logger.info("实验目录 {}", root)
    with exclusive(root):
        try:
            asyncio.run(execute(folder, root, manifest, cfg, cases, plan))
        except BaseException:
            manifest.update(status="interrupted", end=datetime.now().isoformat())
            write_json(root / "manifest.json", manifest)
            raise
        analyze(root)


def run_path(folder, run_id):
    if not re.fullmatch("[a-zA-Z0-9_-]+", run_id):
        raise ValueError("无效运行编号")
    return folder / "outputs" / run_id


def analyze(root):
    from .evaluation import evaluate
    from .plotting import plot

    evaluate(root)
    plot(root)
