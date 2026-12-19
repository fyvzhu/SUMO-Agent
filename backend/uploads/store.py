"""Immutable UUID uploads under hashed owner directories, published atomically."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from backend.infrastructure.artifacts import file_sha256
from .parsing import MAX_UPLOAD_BYTES, merge_boxes, parse_upload
from .traffic_inputs import TrafficInputs


class UploadStore(TrafficInputs):
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    @staticmethod
    def _owner(user_id: str) -> str:
        if not isinstance(user_id, str) or not user_id or len(user_id) > 1000:
            raise ValueError("Invalid upload owner")
        return hashlib.sha256(user_id.encode("utf-8")).hexdigest()

    @staticmethod
    def _name(filename: str) -> str:
        if not isinstance(filename, str) or not filename:
            raise ValueError("Upload filename is required")
        name = filename.replace("\\", "/").split("/")[-1]
        name = "".join(char for char in name if char.isprintable() and char not in ':<>|?*').strip(" .")
        if not name or len(name) > 200:
            raise ValueError("Upload filename is empty or too long")
        return name

    def create(self, user_id: str, data: bytes, filename: str, task_id: str, *, session_id: str | None = None) -> dict:
        owner = self._owner(user_id)
        if not isinstance(task_id, str) or not task_id or len(task_id) > 1000:
            raise ValueError("Upload task ID is required")
        name = self._name(filename)
        parsed = parse_upload(data, Path(name).suffix.lower())
        zones = parsed.pop("zones")
        upload_id = uuid.uuid4().hex
        descriptor = {"id": upload_id, "name": name, **parsed}
        metadata = {"owner": owner, "task_id": task_id, "descriptor": descriptor,
                    "session_id": session_id, "created_at": datetime.utcnow().isoformat() + "Z",
                    "zones": zones, "sha256": hashlib.sha256(data).hexdigest()}
        directory = self.root / owner
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError("Unsafe upload storage directory")
        stage = directory / (".tmp-" + uuid.uuid4().hex)
        stage.mkdir(mode=0o700)
        try:
            self._write(stage / "original", data)
            self._write(stage / "metadata.json", json.dumps(metadata, ensure_ascii=False,
                        allow_nan=False, separators=(",", ":")).encode("utf-8"))
            os.replace(stage, directory / upload_id)
        except BaseException:
            shutil.rmtree(stage)
            raise
        return descriptor

    @staticmethod
    def _write(path: Path, data: bytes):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def get(self, user_id: str, upload_id: str, task_id: str | None = None,
            zone_ids: list[str] | None = None, *, session_id: str | None = None) -> dict:
        owner = self._owner(user_id)
        if not isinstance(upload_id, str) or not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise ValueError("Invalid upload ID")
        directory = self.root / owner / upload_id
        metadata_path, original_path = directory / "metadata.json", directory / "original"
        try:
            for path in (directory.parent, directory, metadata_path, original_path):
                if path.is_symlink() or path.resolve() != path:
                    raise ValueError("Unsafe upload storage path")
            if metadata_path.stat().st_size > 8 * 1024 * 1024 or original_path.stat().st_size > MAX_UPLOAD_BYTES:
                raise ValueError("Invalid stored upload size")
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if metadata.get("owner") != owner or (task_id is not None and metadata.get("task_id") != task_id):
                raise ValueError("Upload is unavailable for this owner or task")
            if session_id is not None and (not session_id or metadata.get("session_id") != session_id):
                raise ValueError("区域文件不属于当前会话")
            descriptor = metadata["descriptor"]
            if "available_modes" not in descriptor:
                raise ValueError("请选择区域文件")
            if descriptor.get("id") != upload_id or file_sha256(original_path) != metadata["sha256"]:
                raise ValueError("Stored upload integrity check failed")
            descriptor["bbox"] = merge_boxes([descriptor["bbox"]])
            if zone_ids is not None:
                if (not isinstance(zone_ids, list) or not zone_ids or len(zone_ids) > 10_000
                        or any(not isinstance(zone, str) for zone in zone_ids)):
                    raise ValueError("Select one or more valid zone IDs")
                if any(zone not in metadata["zones"] for zone in zone_ids):
                    raise ValueError("Selected zone ID is absent from this upload")
                descriptor["bbox"] = merge_boxes([metadata["zones"][zone] for zone in dict.fromkeys(zone_ids)])
            result = {key: descriptor[key] for key in ("id", "name", "kind", "bbox", "available_modes",
                                                     "zone_ids", "feature_count", "crs")}
            if session_id is not None:
                result.update(type='region_input', session_id=session_id, created_at=metadata['created_at'])
            return result
        except (OSError, UnicodeError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Upload is unavailable or invalid") from exc

    def get_region(self, owner, identifier, session_id):
        if not session_id:
            raise ValueError('请选择会话')
        return self.get(owner, identifier, session_id=session_id)

    def list_regions(self, owner, session_id):
        return self._list_owned(owner, session_id, self.get_region)

    def region_path(self, owner, identifier, session_id):
        self.get_region(owner, identifier, session_id)
        return self.root / self._owner(owner) / identifier / 'original'
