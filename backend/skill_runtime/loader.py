"""仅读取白名单技能目录中的声明式 manifest。"""
from pathlib import Path


import yaml
from pydantic import BaseModel, ConfigDict

from .registry import default_registry


class SkillManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    version: str
    entrypoint: str
    description: str


def load_manifest(skill_root: Path, skill_name: str, registry=None) -> SkillManifest:
    spec = (registry or default_registry()).get(skill_name)
    root = Path(skill_root).resolve()
    directory = (root / skill_name).resolve()
    manifest_path = (directory / "skill.yaml").resolve()
    if directory.parent != root or manifest_path.parent != directory:
        raise ValueError("技能目录或 manifest 不得通过符号链接逃逸受控目录")
    if not manifest_path.is_file():
        raise ValueError(f"找不到技能 manifest：{manifest_path}")
    if manifest_path.stat().st_size > 16384:
        raise ValueError("技能 manifest 大小超过 16 KiB")
    try:
        manifest = SkillManifest.model_validate(yaml.safe_load(manifest_path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f"技能 manifest 无效：{exc}") from exc
    if (manifest.name != skill_name or manifest.entrypoint != spec.entrypoint
            or manifest.version != spec.version):
        raise ValueError("manifest 与注册技能不匹配")
    return manifest
