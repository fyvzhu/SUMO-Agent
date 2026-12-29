"""One schema source for the editor and CLI. User messages are opaque business input."""

from typing import Literal
import json
from hashlib import sha256
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator, create_model
import yaml


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Message(Strict):
    text: str = Field(min_length=1, description="发送给 Agent 的真实中文输入")
    files: list[str] = Field(default_factory=list, description="相对本实验 inputs 目录的附件路径")


class Responses(Strict):
    on_ask: dict[str, str] = Field(default_factory=dict, description="字段名到用户补充语句")
    on_invalid: dict[str, str] = Field(default_factory=dict)
    on_file_error: list[Message] = Field(default_factory=list, max_length=1)
    on_resource: dict[str, Message] = Field(default_factory=dict)


class Step(Message):
    when: Literal["confirmation_requested", "clarification_requested", "query_completed", "job_completed"]
    variants: list[str] = Field(default_factory=list)
    occurrence: int = Field(default=1, ge=1)


class Expected(Strict):
    outcome: Literal[
        "completed", "blocked", "answered", "cancelled", "clarification_requested", "suspended", "resumed"
    ]
    validator: Literal[
        "grid_network",
        "real_network",
        "network_query",
        "network_edit",
        "traffic_generation",
        "traffic_query",
        "traffic_edit",
        "signal_control",
        "interaction",
    ]
    parameters: dict[str, int | float | str | bool | list] = Field(
        default_factory=dict, description="独立验收值，不送入模型"
    )
    required_skills: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    required_clarifications: list[str] = Field(default_factory=list)
    answer_pattern: str | None = None
    error_code: str | None = Field(default=None, pattern=r"^E(0[4-9]|10)$")
    max_submissions: int = Field(default=1, ge=0)
    require_new_confirmation: bool = False
    preserve_original_resource: bool = False
    recovery_type: Literal["autonomous", "assisted"] | None = None

    @model_validator(mode="after")
    def validate_target(self):
        if self.answer_pattern:
            try:
                re.compile(self.answer_pattern)
            except re.error as exc:
                raise ValueError("answer_pattern 正则无效") from exc
        if self.outcome == "completed":
            required = {
                "grid_network": {"nx", "ny", "lanes", "road_length_m"},
                "network_edit": {"edge_id", "speed_kmh"},
                "traffic_generation": {"vehicles"},
                "traffic_edit": {"vehicles"},
                "signal_control": {"strategies", "baseline", "primary", "begin", "end"},
                "real_network": {"min_edges"},
            }
            if self.validator == "interaction":
                raise ValueError("完成任务需要具体验收器")
            if self.validator.endswith("_query") and not self.answer_pattern:
                raise ValueError("查询需指定独立答案 answer_pattern")
            if missing := required.get(self.validator, set()) - self.parameters.keys():
                raise ValueError(f"验收缺少字段 {sorted(missing)}")
        return self


class Case(Strict):
    id: str = Field(pattern=r"^E[1-8]_[0-9]{3,}$", description="实验内唯一编号")
    name: str = Field(min_length=1)
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    setup: list[Message] = Field(default_factory=list)
    input: Message
    full_input: Message | None = None
    responses: Responses = Field(default_factory=Responses)
    steps: list[Step] = Field(default_factory=list)
    expected: Expected
    paraphrases: list[str] = Field(default_factory=list)
    fault: Literal["length_unit"] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if len(set((tuple(s.variants), s.when, s.occurrence) for s in self.steps)) != len(self.steps):
            raise ValueError("重复的交互触发条件")
        if (
            self.id.startswith(("E2_", "E5_"))
            and self.expected.outcome != "cancelled"
            and not self.full_input
        ):
            raise ValueError("配对对照需要 full_input")
        number = int(self.id[1])
        if any(set(s.variants) - set(VARIANTS[number]) for s in self.steps):
            raise ValueError("交互步骤含未知实验组")
        if self.paraphrases and number != 8:
            raise ValueError("改写仅用于 E8")
        if "shared" in self.tags and self.expected.validator not in (
            "network_edit",
            "real_network",
            "grid_network",
        ):
            raise ValueError("shared 只用于支持独立路网核验的场景")
        if number == 6 and self.expected.validator != "signal_control":
            raise ValueError("E6 必须为信号控制任务")
        if number != 6 and self.expected.validator == "signal_control":
            raise ValueError("仅 E6 允许远程信号控制")
        if self.fault and not self.id.startswith("E4_"):
            raise ValueError("故障注入仅用于 E4")
        return self

    def messages(self):
        return [
            self.input,
            *([self.full_input] if self.full_input else []),
            *self.setup,
            *self.steps,
            *self.responses.on_resource.values(),
            *self.responses.on_file_error,
        ]


VARIANTS = {
    1: ["function_calling", "full"],
    2: ["complete_input", "no_ask", "forced", "adaptive"],
    3: ["all_skills", "target", "progressive"],
    4: ["basic_feedback", "no_verification", "no_replan", "full"],
    5: ["direct", "update"],
    6: ["full"],
    7: ["continuous", "near", "far", "multiple"],
    8: ["function_calling", "full"],
}


class Config(Strict):
    variants: list[str] = Field(min_length=1)
    repeats: int = Field(default=1, ge=1)
    concurrency: int = Field(default=1, ge=1, le=4)
    max_turns: int = Field(default=10, ge=1)
    case_timeout_seconds: int = Field(default=1200, gt=0)
    heartbeat_seconds: int = Field(default=30, gt=0)
    shuffle: bool = True
    random_seed: int = 42
    include_files: list[str] = Field(default_factory=list)
    exclude_files: list[str] = Field(default_factory=list)
    include_ids: list[str] = Field(default_factory=list)
    include_tags: list[str] = Field(default_factory=list)
    continue_on_failure: bool = True


def attachment(folder, filename):
    base = (folder / "inputs").resolve()
    if filename.startswith("shared/"):
        base = (folder.parent / "inputs").resolve()
    path = (base / filename).resolve()
    if (
        not base.is_relative_to(folder.parent.resolve())
        or not path.is_relative_to(base)
        or not path.is_file()
        or path.suffix.lower() not in {".csv", ".xml", ".json", ".geojson", ".zip", ".txt"}
    ):
        raise ValueError(f"附件不存在或不在 inputs 下 {filename}")
    return path


def bundle(number):
    item = create_model(
        f"Experiment{number}Case",
        __base__=Case,
        id=(str, Field(pattern=rf"^E{number}_[0-9]{{3,}}$", description="本实验唯一编号")),
    )
    return create_model(
        "Dataset",
        __base__=Strict,
        schema_link=(str, Field(default="../cases.schema.json", alias="$schema")),
        cases=(list[item], Field(min_length=1)),
    )


def load(folder, args):
    number = int(folder.name[2:4])
    try:
        data = yaml.safe_load((folder / "config.yaml").read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise ValueError("config.yaml 格式错误") from exc
    if not isinstance(data, dict):
        raise ValueError("config.yaml 需要键值配置")
    for arg, key in [
        ("ids", "include_ids"),
        ("files", "include_files"),
        ("tags", "include_tags"),
        ("variant", "variants"),
        ("repeats", "repeats"),
        ("concurrency", "concurrency"),
    ]:
        if (value := getattr(args, arg)) is not None:
            data[key] = value
    cfg = Config.model_validate(data)
    if len(set(cfg.variants)) != len(cfg.variants) or set(cfg.variants) - set(VARIANTS[number]):
        raise ValueError(f"实验组不可用，可选 {VARIANTS[number]}")
    if number == 6 and (cfg.concurrency != 1 or cfg.repeats != 1):
        raise ValueError("E6 固定每策略一次，场景串行")
    spec = bundle(number)
    found = {}
    paths = sorted((folder / "cases").glob("*.json"))
    if unknown := set(cfg.include_files + cfg.exclude_files) - {p.name for p in paths}:
        raise ValueError(f"找不到用例文件 {unknown}")
    for path in paths:
        if path.name in cfg.exclude_files or cfg.include_files and path.name not in cfg.include_files:
            continue
        try:
            cases = spec.model_validate(json.loads(path.read_text(encoding="utf-8-sig"))).cases
        except ValueError as e:
            raise ValueError(f"{path.name} {e}") from e
        for case in cases:
            if case.id in found:
                raise ValueError(f"{path.name} 重复编号 {case.id}")
            found[case.id] = case
    active = []
    for case in found.values():
        if not case.enabled or cfg.include_ids and case.id not in cfg.include_ids:
            continue
        if cfg.include_tags and not set(case.tags).intersection(cfg.include_tags):
            continue
        for msg in case.messages():
            for name in msg.files:
                attachment(folder, name)
        if number == 6:
            check_signal_inputs(folder, case)
        active.append(case)
    if not active or set(cfg.include_ids) - {c.id for c in active}:
        raise ValueError("没有匹配用例或指定编号不完整")
    return cfg, active


def check_signal_inputs(folder, case):
    p = case.expected.parameters
    strategies = p.get("strategies")
    if (
        not isinstance(strategies, list)
        or not all(isinstance(x, str) and re.fullmatch("[a-z][a-z0-9_]*", x) for x in strategies)
        or len(set(strategies)) != len(strategies)
        or len(strategies) < 2
        or p.get("baseline") not in strategies
        or p.get("primary") not in ("att", "awt", "aql", "completion")
    ):
        raise ValueError(f"{case.id} 需要至少两种不同策略、有效基准和主指标")
    for suffix, key in [(".net.xml", "source_sha256"), (".rou.xml", "demand_sha256")]:
        paths = [attachment(folder, x) for x in case.input.files if x.endswith(suffix)]
        if len(paths) != 1:
            raise ValueError(f"{case.id} 需要一份 {suffix}")
        digest = sha256(paths[0].read_bytes()).hexdigest()
        if p.setdefault(key, digest) != digest:
            raise ValueError(f"{case.id} 请核对 {suffix} 与预期摘要")
