"""Shared timestamp and atomic manifest writing for owned output directories."""
import hashlib
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SHANGHAI = timezone(timedelta(hours=8), 'Asia/Shanghai')
STAMP_FORMAT = '%Y%m%d_%H%M%S_%f'


def file_sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def atomic_replace(source, target):
    """Retry brief Windows sharing locks, retaining the old complete file."""
    for attempt in range(7):
        try:
            os.replace(source,target)
            return
        except PermissionError as exc:
            if getattr(exc,'winerror',None) not in {5,32,33} or attempt==6:
                raise
            from backend.infrastructure.logging import logger
            logger.warning('Atomic file replacement temporarily locked; retry={}',attempt+1)
            time.sleep(.025*(2**attempt))


def now_shanghai():
    return datetime.now(SHANGHAI)


def write_manifest(directory: Path, content: dict, filename: str = 'manifest.json') -> None:
    if Path(filename).name != filename or not filename.endswith('.json') or '/' in filename or '\\' in filename:
        raise ValueError('Invalid manifest filename')
    target = directory / filename
    if target.is_symlink():
        raise ValueError('Manifest must not be a symbolic link')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory,
                                         prefix='.manifest-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(content, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        atomic_replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
