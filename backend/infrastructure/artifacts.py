"""Shared timestamp and atomic manifest writing for owned output directories."""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SHANGHAI = timezone(timedelta(hours=8), 'Asia/Shanghai')
STAMP_FORMAT = '%Y%m%d_%H%M%S_%f'


def now_shanghai():
    return datetime.now(SHANGHAI)


def write_manifest(directory: Path, content: dict) -> None:
    target = directory / 'manifest.json'
    if target.is_symlink():
        raise ValueError('Manifest must not be a symbolic link')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory,
                                         prefix='.manifest-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(content, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
