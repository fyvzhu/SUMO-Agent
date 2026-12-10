"""Persistent resource views. sender_id is ownership isolation, not authentication."""
import hashlib
import json
import math
import re
from pathlib import Path, PureWindowsPath

from sqlalchemy import select

from backend.model.network_record import NetworkRecord

ARTIFACT_KINDS = frozenset({"network", "osm", "metadata", "log"})


class JobConflictError(ValueError):
    pass


class ArtifactUnavailableError(JobConflictError):
    pass


def owner_key(owner_id: str) -> str:
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 512:
        raise ValueError("sender_id must be a non-empty string of at most 512 characters")
    return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def safe_text(value, root: Path, limit: int | None = 2000) -> str:
    text = str(value).replace(str(root), "[workspace]")
    text = text.replace(root.as_posix(), "[workspace]")
    text = re.sub(r"[A-Za-z]:[\\/][^\s\"'<>]+", "[path]", text)
    text = re.sub(r"(?<![\w:])/(?:[^\s/\"'<>]+/)*[^\s\"'<>]+", "[path]", text)
    return text[:limit]


def job_view(row) -> dict:
    return {
        "id": row.id, "job_id": row.id, "network_id": row.network_id,
        "request_id": row.request_id, "status": row.status, "progress": row.progress,
        "parameters": json.loads(row.parameters_json), "error": row.error,
        **{key: getattr(row, key).isoformat() if getattr(row, key) else None
           for key in ("created_at", "updated_at", "started_at", "finished_at")},
    }


def public_metadata(raw: dict) -> dict:
    if not isinstance(raw, dict):
        return {}

    def numeric(value):
        if isinstance(value, bool) or value is None:
            return True
        if isinstance(value, (int, float)):
            return not isinstance(value, float) or math.isfinite(value)
        if isinstance(value, list):
            return all(numeric(child) for child in value)
        if isinstance(value, dict):
            return all(key in {"west", "south", "east", "north", "min_lon", "min_lat",
                               "max_lon", "max_lat", "minlon", "minlat", "maxlon", "maxlat"}
                       and numeric(child) for key, child in value.items())
        return False
    allowed = ("nodes", "edges", "tls_count", "bbox", "validated")
    result = {key: value for key, value in raw.items() if key in allowed and numeric(value)}
    # Keep data attribution in downloadable metadata without publishing CLI or local paths.
    result.update({"osm_attribution": "© OpenStreetMap contributors", "osm_license": "ODbL 1.0",
                   "osm_copyright_url": "https://www.openstreetmap.org/copyright"})
    return result


def network_view(row) -> dict:
    kinds = json.loads(row.artifacts_json)
    return {
        "id": row.id, "network_id": row.id, "job_id": row.job_id,
        "status": row.status, "parameters": json.loads(row.parameters_json),
        "metadata": public_metadata(json.loads(row.metadata_json)),
        "artifacts": sorted(key for key in kinds if key in ARTIFACT_KINDS),
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
    }


class ResourceAccess:
    async def list_networks(self, owner_id: str) -> list:
        async with self.session_factory() as session:
            rows = (await session.scalars(select(NetworkRecord).where(
                NetworkRecord.owner_id == owner_key(owner_id),
                NetworkRecord.status == "SUCCESS",
            ).order_by(NetworkRecord.created_at.desc()))).all()
            return [network_view(row) for row in rows]

    async def get_network(self, owner_id: str, network_id: str) -> dict | None:
        async with self.session_factory() as session:
            row = await session.scalar(select(NetworkRecord).where(
                NetworkRecord.id == network_id,
                NetworkRecord.owner_id == owner_key(owner_id),
                NetworkRecord.status == "SUCCESS",
            ))
            return network_view(row) if row else None

    async def artifact(self, owner_id: str, network_id: str, kind: str) -> Path | None:
        key = owner_key(owner_id)
        if kind not in ARTIFACT_KINDS:
            return None
        async with self.session_factory() as session:
            row = await session.scalar(select(NetworkRecord).where(
                NetworkRecord.id == network_id, NetworkRecord.owner_id == key,
            ))
            if row is None:
                return None
            if row.status != "SUCCESS":
                raise ArtifactUnavailableError("Network artifacts are not ready")
            relative = json.loads(row.artifacts_json).get(kind)
            if not isinstance(relative, str) or not relative:
                return None
            windows_path = PureWindowsPath(relative)
            if (Path(relative).is_absolute() or windows_path.drive or windows_path.root
                    or ".." in Path(relative).parts or ".." in windows_path.parts):
                return None
            try:
                directory = self.output_store.resolve(key, row.id, row.output_dir)
                path = (directory / relative).resolve()
                if not path.is_relative_to(directory) or not path.is_file():
                    return None
            except (OSError, ValueError, RuntimeError):
                return None
            return path
