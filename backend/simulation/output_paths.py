"""Allocate and resolve owned output runs and explicit custom bindings."""
import re
import json
from datetime import timedelta
from pathlib import Path

from backend.infrastructure.artifacts import STAMP_FORMAT, now_shanghai
from backend.simulation.resources import owner_key

RUN_NAME = re.compile(r'output_\d{8}_\d{6}_\d{6}\Z')


class OutputDirectoryError(ValueError):
    """A requested directory could not be prepared; no alternate is selected."""


class OutputStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def manifest_directory(self, owner, network_id):
        from backend.config.config import settings
        if not re.fullmatch(r'[a-f0-9]{64}',owner) or not re.fullmatch(r'[A-Za-z0-9-]{1,64}',network_id):
            raise ValueError('无效的资源归属。')
        base = settings.workspace_root if self.root == settings.output_root.resolve() else self.root.parent / 'workspace'
        directory = base.resolve() / 'manifests' / owner / network_id
        if directory.resolve() != directory:
            raise ValueError('清单目录不能使用链接。')
        return directory

    def _user_directory(self, user_id: str) -> Path:
        key = owner_key(user_id)
        label = re.sub(r'[^\w-]+', '_', user_id, flags=re.UNICODE).strip('_.-')[:40] or 'user'
        return self.root / f'{label}__{key[:12]}'

    def highest_session_number(self, user_id: str) -> int:
        """Recover deleted session numbers from this owner's default output folders."""
        directory = self._user_directory(user_id)
        if not directory.is_dir() or directory.resolve() != directory:
            return 0
        highest = 0
        for child in directory.iterdir():
            match = re.fullmatch(r'session_(\d{3,})_\d{8}_\d{6}_\d{6}', child.name)
            if match and child.is_dir() and child.resolve() == child:
                highest = max(highest, int(match[1]))
        return highest

    def allocate(self, user_id: str, session_id: str) -> Path:
        if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session_id):
            raise ValueError('Invalid output session identifier')
        user_dir = self._user_directory(user_id)
        user_dir.mkdir(parents=True, exist_ok=True)
        if user_dir.resolve() != user_dir or not user_dir.resolve().is_relative_to(self.root):
            raise ValueError('Invalid owner output directory')
        session_dir=user_dir/session_id
        session_dir.mkdir(exist_ok=True)
        if session_dir.resolve()!=session_dir or not session_dir.resolve().is_relative_to(user_dir):
            raise ValueError('Invalid session output directory')
        user_dir=session_dir
        stamp = now_shanghai()
        for attempt in range(1000):
            directory = user_dir / ('output_' + (stamp + timedelta(microseconds=attempt)).strftime(STAMP_FORMAT))
            try:
                directory.mkdir(exist_ok=False)
                return directory
            except FileExistsError:
                continue
        raise RuntimeError('Unable to allocate a unique output timestamp')

    def allocate_custom(self, user_id: str, output_dir: str, network_id: str) -> tuple[Path, dict]:
        if not isinstance(output_dir, str) or not output_dir.strip() or len(output_dir) > 2048:
            raise ValueError('Invalid explicit output directory')
        if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', network_id):
            raise ValueError('Invalid network identifier')
        path = Path(output_dir).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        records = self.root / '.bindings'
        records.mkdir(parents=True, exist_ok=True)
        stamp = now_shanghai()
        for attempt in range(1000):
            run_stamp = (stamp + timedelta(microseconds=attempt)).strftime(STAMP_FORMAT)
            try:
                (records / ('stamp_' + run_stamp)).mkdir()
            except FileExistsError:
                continue
            manifest = 'manifest_' + run_stamp + '.json'
            if (path / manifest).exists() or any(path.glob('*_' + run_stamp + '.*')):
                continue
            binding = {'owner': owner_key(user_id), 'network_id': network_id, 'directory': str(path),
                       'manifest_name': manifest, 'run_stamp': run_stamp}
            with (records / (network_id + '.json')).open('x', encoding='utf-8') as stream:
                json.dump(binding, stream)
            return path, binding
        raise ValueError('Unable to reserve custom output files')

    def resolve(self, owner: str, network_id: str, recorded_path: str, binding: dict | None = None) -> Path:
        if not re.fullmatch(r'[0-9a-f]{64}', owner) or not isinstance(recorded_path, str) or not recorded_path:
            raise ValueError('Invalid recorded output directory')
        path = Path(recorded_path).resolve()
        if binding is not None:
            if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', network_id):
                raise ValueError('Invalid custom network identifier')
            record = self.root / '.bindings' / (network_id + '.json')
            if record.is_symlink() or not record.is_file():
                raise ValueError('Missing custom output binding')
            saved = json.loads(record.read_text(encoding='utf-8'))
            if (saved != binding or saved.get('owner') != owner or saved.get('network_id') != network_id
                    or saved.get('directory') != str(path)):
                raise ValueError('Custom output ownership mismatch')
            return path
        if path.is_relative_to(self.root):
            parts = path.relative_to(self.root).parts
            if (len(parts)==3 and parts[0].endswith('__'+owner[:12])
                    and re.fullmatch(r'[A-Za-z0-9_-]{1,80}',parts[1]) and RUN_NAME.fullmatch(parts[2])):
                return path
        raise ValueError('Output directory is outside its owner or configured roots')
