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
