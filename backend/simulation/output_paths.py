"""One allocator/resolver for new runs and explicitly configured legacy resources."""
import re
from datetime import timedelta
from pathlib import Path

from backend.infrastructure.artifacts import STAMP_FORMAT, now_shanghai
from backend.simulation.resources import owner_key

RUN_NAME = re.compile(r'output_\d{8}_\d{6}_\d{6}\Z')


class OutputStore:
    def __init__(self, root: Path, legacy_root: Path | None = None):
        self.root = Path(root).resolve()
        self.legacy_root = Path(legacy_root).resolve() if legacy_root is not None else self.root

    def allocate(self, sender_id: str) -> Path:
        key = owner_key(sender_id)
        label = re.sub(r'[^\w-]+', '_', sender_id, flags=re.UNICODE).strip('_.-')[:40] or 'user'
        user_dir = self.root / f'{label}__{key[:12]}'
        user_dir.mkdir(parents=True, exist_ok=True)
        if user_dir.resolve() != user_dir or not user_dir.resolve().is_relative_to(self.root):
            raise ValueError('Invalid owner output directory')
        stamp = now_shanghai()
        for attempt in range(1000):
            directory = user_dir / ('output_' + (stamp + timedelta(microseconds=attempt)).strftime(STAMP_FORMAT))
            try:
                directory.mkdir(exist_ok=False)
                return directory
            except FileExistsError:
                continue
        raise RuntimeError('Unable to allocate a unique output timestamp')

    def resolve(self, owner: str, network_id: str, recorded_path: str) -> Path:
        if not re.fullmatch(r'[0-9a-f]{64}', owner) or not isinstance(recorded_path, str) or not recorded_path:
            raise ValueError('Invalid recorded output directory')
        path = Path(recorded_path).resolve()
        if path.is_relative_to(self.root):
            parts = path.relative_to(self.root).parts
            if (len(parts) == 2 and parts[0].endswith('__' + owner[:12])
                    and RUN_NAME.fullmatch(parts[1])):
                return path
        for root in {self.root, self.legacy_root}:
            expected = root / owner / network_id
            if path == expected and expected.resolve() == expected and path.is_relative_to(root):
                return path
        raise ValueError('Output directory is outside its owner or configured roots')
