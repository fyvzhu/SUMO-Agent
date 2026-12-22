"""Immutable identifiers only. Physical paths stay in the artifact store."""

from dataclasses import dataclass, asdict


@dataclass(frozen=True, slots=True)
class ResourceRef:
    resource_id: str
    resource_type: str
    filename: str
    session_id: str
    source: str
    sha256: str | None = None

    @classmethod
    def from_record(cls, record, kind, session_id):
        origin = record.get('parameters', {}).get('network_type')
        uploaded = origin == 'uploaded' or record.get('type') == 'demand_input' or 'available_modes' in record
        # A generated ROU's source_sha256 belongs to the parent NET.
        digest_key = 'demand_sha256' if kind == 'demand' else 'source_sha256'
        return cls(
            record['id'],
            kind,
            record.get('filename') or record.get('name') or record['id'],
            session_id,
            'uploaded' if uploaded else 'generated',
            record.get('sha256') or record.get('metadata', {}).get(digest_key),
        )

    def to_dict(self):
        return asdict(self)


def resource_aliases(row):
    """Exact, session-scoped resource labels shared by selection and rebinding."""
    return [name for name in (row['id'], row.get('filename'), row.get('name'),
                               row.get('parameters', {}).get('network_name')) if name]


def matching_resources(rows, reference):
    by_id = [row for row in rows if row['id'] == reference]
    return by_id or [row for row in rows if reference in resource_aliases(row)]


def record_binding(task, role, record, kind, session_id):
    """Versions belong to one task role. Prior revisions are evidence, never active inputs."""
    from backend.uploads.analysis import evidence
    from backend.infrastructure.logging import logger

    ref = ResourceRef.from_record(record, kind, session_id).to_dict()
    history = task.file_history.setdefault(role, [])
    if not history or history[-1]['resource_id'] != ref['resource_id'] or (
        ref['sha256'] and history[-1]['sha256'] != ref['sha256']
    ):
        version = history[-1]['version'] + 1 if history else 1
        history.append(dict(**ref, version=version, profile=evidence(record)))
        del history[:-8]
        logger.bind(session_id=session_id).info('[文件版本] 角色={} 版本={} 来源={}', role, version, ref['source'])
    task.resources[role] = ref


def active_files(task):
    """Only expose evidence for references which are still bound."""
    for role, ref in task.resources.items():
        history = task.file_history.get(role, [])
        if history and history[-1]['resource_id'] == ref['resource_id']:
            yield role, history[-1]
