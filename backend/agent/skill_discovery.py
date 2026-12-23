"""Read-only skill catalog. Only registered tools can execute domain code."""
from functools import lru_cache
from backend.config.config import settings
from backend.infrastructure.logging import logger
from backend.skill_runtime.operations import operations, TRAFFIC_COMMON_FIELDS
from backend.skill_runtime.loader import load_manifest
from backend.skill_runtime.registry import GUIDES, NETWORK, default_registry, task_spec

REFERENCE_FIELDS = {"network_id","network_reference","demand_id","demand_reference","scope_all"}
ROOT = settings.skill_root
SKILLS = default_registry().selectable


def choices(skill):
    kind = SKILLS.get(skill)
    if not kind:
        return {}
    options = operations(kind)
    spec = default_registry().get(skill)
    if kind == NETWORK:
        if spec.job_key[0] == 'simplified':
            return {'simplified': options['simplified']}
        return options['real']['area_mode']
    return options


@lru_cache(maxsize=1)
def skill_files():
    """Only registry-approved documents are visible in the agent filesystem."""
    docs = {}
    for name in (*SKILLS, *GUIDES):
        load_manifest(ROOT, name)
        root = (ROOT / name).resolve()
        paths = [root / 'SKILL.md']
        for folder in ('references', 'assets'):
            paths.extend((root / folder).rglob('*'))
        for path in paths:
            if (path.is_file() and path.resolve().is_relative_to(root)
                    and path.suffix.lower() in {'.md', '.json', '.geojson', '.txt', '.csv', '.xml'}
                    and path.stat().st_size <= 32768):
                docs[f'/skills/{name}/{path.relative_to(root).as_posix()}'] = path.read_text(encoding='utf-8-sig')
    logger.info('已挂载只读 Skill 文档 {} 份', len(docs))
    return docs


def scope(kind, op, spec):
    fixed = {} if op == "undetermined" else {task_spec(kind).selector: op}
    if kind == NETWORK:
        if op == "simplified":
            return fixed, spec
        return ({"network_type": "real", **({"area_mode": op} if fixed else {})},
                spec if isinstance(spec, list) else [])
    fields = set(spec["fields"] if spec else ())
    if kind == "traffic_generation" and op == "undetermined":
        # Only the common inputs are safe before distinguishing e.g. GPS from OD.
        fields.update(TRAFFIC_COMMON_FIELDS)
    if kind == "traffic_edit" and op == "undetermined":
        # Both fewer trips and rerouting can reduce traffic on the same road.
        # Keep the shared target and magnitude without granting either operation.
        fields.update(("road_name", "factor"))
    if kind == "network_query":
        fields.add("view")
    return fixed, set(REFERENCE_FIELDS) | fields


