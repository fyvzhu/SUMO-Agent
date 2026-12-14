"""One allocator/resolver for new runs and explicitly configured legacy resources."""
import re
import json
from datetime import timedelta
from pathlib import Path

from backend.infrastructure.artifacts import STAMP_FORMAT, now_shanghai
from backend.simulation.resources import owner_key

RUN_NAME = re.compile(r'output_\d{8}_\d{6}_\d{6}\Z')


class OutputStore:
    def __init__(self, root: Path, legacy_root: Path | None = None):
        self.root = Path(root).resolve()
        self.legacy_root = Path(legacy_root).resolve() if legacy_root is not None else self.root

    def allocate(self, sender_id: str,session_id: str | None=None) -> Path:
        key = owner_key(sender_id)
        label = re.sub(r'[^\w-]+', '_', sender_id, flags=re.UNICODE).strip('_.-')[:40] or 'user'
        user_dir = self.root / f'{label}__{key[:12]}'
        user_dir.mkdir(parents=True, exist_ok=True)
        if user_dir.resolve() != user_dir or not user_dir.resolve().is_relative_to(self.root):
            raise ValueError('Invalid owner output directory')
        if session_id is not None:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',session_id):
                raise ValueError('Invalid output session identifier')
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

    def allocate_custom(self, sender_id: str, output_dir: str, network_id: str) -> tuple[Path, dict]:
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
            binding = {'owner': owner_key(sender_id), 'network_id': network_id, 'directory': str(path),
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
            if (len(parts) == 2 and parts[0].endswith('__' + owner[:12])
                    and RUN_NAME.fullmatch(parts[1])):
                return path
            if (len(parts)==3 and parts[0].endswith('__'+owner[:12])
                    and re.fullmatch(r'[A-Za-z0-9_-]{1,80}',parts[1]) and RUN_NAME.fullmatch(parts[2])):
                return path
        for root in {self.root, self.legacy_root}:
            expected = root / owner / network_id
            if path == expected and expected.resolve() == expected and path.is_relative_to(root):
                return path
        raise ValueError('Output directory is outside its owner or configured roots')
