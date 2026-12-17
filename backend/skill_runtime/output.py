"""Exclusive artifact names for empty default runs or explicit custom folders."""
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.infrastructure.artifacts import STAMP_FORMAT, now_shanghai, write_manifest


class OutputRun:
    def __init__(self, directory: Path, manifest_name='manifest.json', allow_existing_output=False):
        if manifest_name != 'manifest.json' and not re.fullmatch(r'manifest_\d{8}_\d{6}_\d{6}\.json', manifest_name):
            raise ValueError('Invalid manifest filename')
        if allow_existing_output and manifest_name == 'manifest.json':
            raise ValueError('Custom output requires a unique timestamped manifest')
        self.directory = Path(directory).resolve()
        self.manifest_name = manifest_name
        self.manifest_path = self.directory / manifest_name
        self.stamp = (manifest_name[9:-5] if manifest_name != 'manifest.json' else
            self.directory.name[7:] if re.fullmatch(r'output_\d{8}_\d{6}_\d{6}', self.directory.name) else
            now_shanghai().strftime(STAMP_FORMAT))
        self.directory.mkdir(parents=True, exist_ok=True)
        if not allow_existing_output and any(self.directory.iterdir()):
            raise ValueError(f'输出目录必须为空，禁止覆盖已有产物：{self.directory}')
        if self.manifest_path.exists() or self.manifest_path.is_symlink():
            raise ValueError('禁止覆盖已有 manifest')
        self.marker = self.directory / ('.skill-reserved' if manifest_name == 'manifest.json' else f'.{manifest_name}.reserved')
        self.token = uuid4().hex
        try:
            with self.marker.open('x', encoding='utf-8') as stream:
                stream.write(self.token)
        except FileExistsError as exc:
            raise ValueError('输出产物已被其他执行占用') from exc
        self.content = {'status': 'RUNNING', 'run_stamp': self.stamp,
                        'created_at': datetime.now(timezone.utc).isoformat()}
        try:
            # Claim the manifest atomically as well as the cooperative lock. A
            # competing writer may create it after our initial existence check.
            with self.manifest_path.open('x', encoding='utf-8') as stream:
                json.dump(self.content, stream, ensure_ascii=False, allow_nan=False)
        except FileExistsError as exc:
            self.marker.unlink()
            raise ValueError('禁止覆盖已有 manifest') from exc

    async def notify(self, message, progress):
        self.content['progress'] = message
        self.save()
        if progress is not None:
            await progress(message)

    def save(self, content=None):
        if content is not None:
            self.content = content
        write_manifest(self.directory, self.content, self.manifest_name)

    def finish(self, content):
        self.save(content)
        self.marker.unlink()

    def fail(self, exc):
        if getattr(exc, 'report', None) is not None:
            self.content['validation'] = exc.report
            self.content['quality_status'] = exc.report.get('status', 'fail')
        self.content.update(status='CANCELED' if isinstance(exc, asyncio.CancelledError) else 'FAILED',
            error=f'{type(exc).__name__}: {exc}', finished_at=datetime.now(timezone.utc).isoformat())
        self.save()

    def reserve(self, suffix, prefix):
        path = self.directory / f'{prefix}_{self.stamp}{suffix}'
        try:
            with path.open('xb'):
                pass
        except FileExistsError as exc:
            raise ValueError('禁止覆盖已有产物') from exc
        return path
