"""Backfill session ownership of historical region uploads. Dry run unless --apply."""
import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def migrate_owner(store, user, sessions, backup, *, apply=False):
    # Only the server can create an upload turn with a verified digest.
    references = defaultdict(set)
    for session in sessions:
        for turn in session['turns']:
            obj = turn['user_message'].get('object') or {}
            if obj.get('type') == 'upload' and re.fullmatch('[a-f0-9]{32}', obj.get('id', '')):
                digest = obj.get('attributes', {}).get('file_sha256')
                references[obj['id']].add((session['session_id'], digest))

    count = 0
    for identifier, matches in references.items():
        if len(matches) != 1:
            continue
        sid, digest = next(iter(matches))
        if not sid or not digest:
            continue
        try:
            # Verifies owner, path, region format, id and original file contents.
            store.get(user, identifier)
        except ValueError:
            continue
        directory = store.root / store._owner(user) / identifier
        path = directory / 'metadata.json'
        raw = path.read_bytes()
        metadata = json.loads(raw)
        if metadata.get('session_id') or metadata['sha256'] != digest:
            continue
        count += 1
        if not apply:
            continue
        backup.mkdir(parents=True, exist_ok=True)
        store._write(backup / f'{identifier}.json', raw)
        timestamp = (directory / 'original').stat().st_mtime
        metadata.update(session_id=sid, created_at=datetime.fromtimestamp(timestamp, timezone.utc).isoformat())
        stage = directory / f'.metadata-{uuid4().hex}.tmp'
        try:
            store._write(stage, json.dumps(metadata, ensure_ascii=False).encode())
            if path.read_bytes() != raw:
                raise RuntimeError('区域文件元数据已变化，请重新核对。')
            stage.replace(path)
            store.get_region(user, identifier, sid)
        finally:
            stage.unlink(missing_ok=True)
    return count


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.config.config import settings
    from backend.uploads import UploadStore
    from backend.simulation.resources import owner_key

    backup = settings.workspace_root / 'migration-backups' / f'regions-{uuid4().hex}'
    store = UploadStore(settings.upload_root)
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    count = 0
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text('SELECT user_id, state_json FROM dialogue_states'))
            for owner, raw in rows:
                state = json.loads(raw)
                if owner_key(state['user_id']) != owner:
                    raise ValueError('会话归属不符，已停止迁移。')
                count += migrate_owner(store, state['user_id'], state['sessions'], backup, apply=args.apply)
    finally:
        await engine.dispose()
    print(json.dumps({'updated' if args.apply else 'pending': count,
                      'backup': str(backup) if backup.exists() else None}, ensure_ascii=False))


if __name__ == '__main__':
    asyncio.run(main())
