"""Read bounded declarative SKILL.md frontmatter from registered directories."""
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, StrictStr, Field

from .registry import default_registry


class SkillMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, StrictStr] = Field(init=False)
    version: StrictStr


class SkillManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    description: StrictStr
    metadata: SkillMetadata
    license: StrictStr | None = None
    compatibility: StrictStr | None = None
    allowed_tools: StrictStr | None = Field(default=None, alias="allowed-tools")

    @property
    def version(self) -> str:
        return self.metadata.version

    @property
    def entrypoint(self) -> str:
        return f"builtin:{self.name}"


def load_manifest(skill_root: Path, skill_name: str, registry=None) -> SkillManifest:
    spec = (registry or default_registry()).get(skill_name)
    root = Path(skill_root).resolve()
    directory = (root / skill_name).resolve()
    path = (directory / "SKILL.md").resolve()
    if directory.parent != root or path.parent != directory:
        raise ValueError("技能目录或 SKILL.md 不得通过符号链接逃逸受控目录")
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("找不到 SKILL.md，或文件超过 64 KiB")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        if not lines or lines[0] != "---":
            raise ValueError("SKILL.md 缺少 YAML frontmatter")
        end = lines.index("---", 1)
        header = "\n".join(lines[1:end])
        if len(header.encode("utf-8")) > 16384:
            raise ValueError("frontmatter 超过 16 KiB")
        data = yaml.safe_load(header)
        if not isinstance(data, dict):
            raise ValueError('frontmatter 必须为对象')
        metadata = data.setdefault('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须为对象')
        metadata.setdefault('version', spec.version)
        manifest = SkillManifest.model_validate(data)
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f"技能 manifest 无效：{exc}") from exc
    if manifest.name != skill_name or manifest.version != spec.version:
        raise ValueError("manifest 与注册技能不匹配")
    return manifest
