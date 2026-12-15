"""Explicit offline identity migration. Preview by default; never a runtime alias.

Run from the project root with the existing application environment. Stop the
application and back up its database before --apply. MySQL DDL implicitly
commits: the additional local snapshot records the exact data before changes,
and an interrupted migration can be safely rerun. No credentials are printed.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import sys
from uuid import uuid4

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine


def _identity(document, owner, *, required):
    if not isinstance(document, dict):
        raise ValueError('Identity document must be an object')
    old, current = document.get('sender_id'), document.get('user_id')
    if old is not None and current is not None and old != current:
        raise ValueError('Conflicting identity fields; no changes applied')
    value = current if current is not None else old
    if value is None:
        if required:
            raise ValueError('Persisted state is missing its identity')
        return document
    if (not isinstance(value, str) or not value.strip() or len(value) > 128
            or hashlib.sha256(value.encode('utf-8')).hexdigest() != owner):
        raise ValueError('Persisted identity does not match its owner')
    document['user_id'] = value
    document.pop('sender_id', None)
    return document


def convert_state(document: dict, owner: str) -> dict:
    """Convert only schema-defined identity positions, never user attributes."""
    target = _identity(copy.deepcopy(document), owner, required=True)
    turns = [turn for session in target.get('sessions', []) for turn in session.get('turns', [])]
    if target.get('pending_turn'):
        turns.append(target['pending_turn'])
    for turn in turns:
        _identity(turn['user_message'], owner, required=True)
    return target


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _manifest_plan(rows, roots):
    if roots is None:
        return []
    roots = [Path(root).resolve() for root in roots]
    plans = {}
    for row in rows:
        directory = Path(row['output_dir'])
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError('Output directory must be a canonical non-symlink path')
        if not any(directory.is_relative_to(root) for root in roots):
            raise ValueError('An output directory is outside the explicitly allowed migration roots')
        metadata = json.loads(row['metadata_json'])
        artifacts = json.loads(row['artifacts_json'])
        filename = artifacts.get('metadata') or metadata.get('_output_binding', {}).get('manifest_name', 'manifest.json')
        if not isinstance(filename, str) or PureWindowsPath(filename).name != filename or Path(filename).name != filename:
            raise ValueError('Invalid manifest filename')
        path = directory / filename
        if not path.exists():
            if row['status'] == 'SUCCESS':
                raise ValueError('A successful resource manifest is missing')
            continue
        if path.is_symlink() or path.resolve() != path:
            raise ValueError('Manifest path is not a regular owned path')
        original = path.read_text(encoding='utf-8')
        manifest = json.loads(original)
        if manifest.get('owner_id', row['owner_id']) != row['owner_id']:
            raise ValueError('Manifest ownership differs from its database record')
        converted = _identity(copy.deepcopy(manifest), row['owner_id'], required=False)
        if converted != manifest:
            plans[str(path)] = {'path': str(path), 'original': original, 'converted': _encoded(converted)}
    return list(plans.values())


async def migrate_identity(engine, *, apply=False, output_roots=None, backup_directory=None):
    """Validate all rows before any write; return counts without identity values."""
    async with engine.connect() as connection:
        schema = await connection.run_sync(lambda conn: {
            table: [column['name'] for column in inspect(conn).get_columns(table)]
            for table in inspect(conn).get_table_names() if table in {'dialogue_states', 'simulation_networks'}})
        columns = schema.get('dialogue_states', [])
        names = [name for name in ('sender_id', 'user_id') if name in columns]
        if len(names) != 1:
            raise ValueError('Expected exactly one identity column in dialogue_states')
        identity_column = names[0]
        states = [dict(row) for row in (await connection.execute(text(
            f'SELECT `{identity_column}` AS owner, state_json FROM dialogue_states ORDER BY `{identity_column}`'))).mappings()]
        networks = ([dict(row) for row in (await connection.execute(text(
            'SELECT id, owner_id, metadata_json, artifacts_json, output_dir, status FROM simulation_networks ORDER BY id'))).mappings()]
            if 'simulation_networks' in schema else [])
    state_changes = []
    for row in states:
        original = json.loads(row['state_json'])
        converted = convert_state(original, row['owner'])
        if converted != original:
            state_changes.append({**row, 'converted': _encoded(converted)})
    network_changes = []
    for row in networks:
        original = json.loads(row['metadata_json'])
        converted = _identity(copy.deepcopy(original), row['owner_id'], required=False)
        if converted != original:
            network_changes.append({**row, 'converted': _encoded(converted)})
    manifests = _manifest_plan(networks, output_roots)
    report = {'mode': 'apply' if apply else 'preview', 'rename_column': identity_column == 'sender_id',
              'states_checked': len(states), 'states_changed': len(state_changes),
              'resources_checked': len(networks), 'resources_changed': len(network_changes),
              'manifests_changed': len(manifests), 'manifests_checked': output_roots is not None}
    if not apply or not (report['rename_column'] or state_changes or network_changes or manifests):
        return report
    if backup_directory is None:
        raise ValueError('Applying requires a backup_directory for the pre-migration snapshot')
    backup_root = Path(backup_directory).resolve()
    backup_root.mkdir(parents=True, exist_ok=True)
    snapshot = backup_root / ('identity_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_') + uuid4().hex + '.json')
    descriptor = os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        stream.write(_encoded({'schema': schema, 'states': states, 'networks': networks, 'manifests': manifests}))
        stream.flush()
        os.fsync(stream.fileno())
    async with engine.begin() as connection:
        for row in state_changes:
            result = await connection.execute(text(
                f'UPDATE dialogue_states SET state_json=:converted WHERE `{identity_column}`=:owner AND state_json=:original'),
                {'converted': row['converted'], 'owner': row['owner'], 'original': row['state_json']})
            if result.rowcount != 1:
                raise ValueError('Dialogue changed after preview; stop the application and retry')
        for row in network_changes:
            result = await connection.execute(text(
                'UPDATE simulation_networks SET metadata_json=:converted WHERE id=:id AND metadata_json=:original'),
                {'converted': row['converted'], 'id': row['id'], 'original': row['metadata_json']})
            if result.rowcount != 1:
                raise ValueError('Resource changed after preview; stop the application and retry')
    if identity_column == 'sender_id':
        async with engine.begin() as connection:
            await connection.execute(text('ALTER TABLE dialogue_states RENAME COLUMN sender_id TO user_id'))
    for manifest in manifests:
        path = Path(manifest['path'])
        if path.read_text(encoding='utf-8') != manifest['original']:
            raise ValueError('Manifest changed after preview; retry while the application is stopped')
        temporary = path.with_name('.identity-' + uuid4().hex + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                stream.write(manifest['converted'])
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    report['snapshot'] = str(snapshot)
    return report


async def _main(options):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.config.config import settings
    url = os.environ.get('MIGRATION_DATABASE_URL') or settings.database_url
    from sqlalchemy.engine import make_url
    parsed = make_url(url)
    if (parsed.drivername != 'mysql+aiomysql' or not parsed.database
            or parsed.database in {'mysql', 'sys', 'information_schema', 'performance_schema', 'commerce', 'customer_service'}):
        raise ValueError('Use a dedicated SUMO Agent MySQL database')
    engine = create_async_engine(parsed, echo=False)
    try:
        roots = options.output_root or [settings.output_root]
        report = await migrate_identity(engine, apply=options.apply, output_roots=roots,
                                        backup_directory=options.backup_dir)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Write changes; default only previews')
    parser.add_argument('--output-root', type=Path, action='append', help='Explicit trusted output roots, repeatable')
    parser.add_argument('--backup-dir', type=Path, default=Path('workspace/migration-backups'))
    try:
        asyncio.run(_main(parser.parse_args()))
    except Exception as exc:
        # Driver exception strings can contain connection URLs or SQL values.
        print('Migration failed: ' + type(exc).__name__ + '. Inspect the migration inputs; no credentials are logged.', file=sys.stderr)
        raise SystemExit(1)
