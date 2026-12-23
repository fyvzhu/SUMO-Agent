"""Exclusive artifact names for empty default runs or explicit custom folders."""
import asyncio
import json
import re
import os
from tempfile import TemporaryDirectory

from backend.infrastructure.logging import logger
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
        self._work = None
        self._outputs = []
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

    @property
    def work(self):
        # All intermediate filenames are local to this attempt, even in a shared custom folder.
        if self._work is None:
            self._work = TemporaryDirectory(prefix='.sumo-', dir=self.directory)
        return Path(self._work.name)

    def _cleanup(self):
        if self._work:
            self._work.cleanup()
            self._work = None
        self.marker.unlink(missing_ok=True)

    def finish(self, content):
        linked = []
        try:
            for source in self._outputs:
                if source.is_symlink() or not source.is_file() or not source.stat().st_size:
                    raise ValueError('候选产物缺失或为空')
                target = self.directory / source.name
                # Same volume, atomic no-clobber publication. A concurrent file wins.
                os.link(source, target)
                linked.append((source, target))
            self.save(content)
        except BaseException:
            for source, target in linked:
                if target.exists() and source.samefile(target):
                    target.unlink()
            raise
        self._cleanup()
        logger.info('[发布] 业务核验通过，已发布 {} 份生成文件', len(linked))

    def fail(self, exc):
        if getattr(exc, 'report', None) is not None:
            self.content['validation'] = exc.report
            self.content['quality_status'] = exc.report.get('status', 'fail')
        self.content.update(status='CANCELED' if isinstance(exc, asyncio.CancelledError) else 'FAILED',
            error=f'{type(exc).__name__}: {exc}', finished_at=datetime.now(timezone.utc).isoformat())
        try:
            self.save()
        finally:
            self._cleanup()

    def reserve(self, suffix, prefix):
        name = f'{prefix}_{self.stamp}{suffix}'
        return self.named(name)

    def named(self, name):
        if Path(name).name != name or (self.directory / name).exists():
            raise ValueError('禁止覆盖已有产物')
        path = self.work / name
        try:
            with path.open('xb'):
                pass
        except FileExistsError as exc:
            raise ValueError('禁止覆盖已有产物') from exc
        self._outputs.append(path)
        return path
