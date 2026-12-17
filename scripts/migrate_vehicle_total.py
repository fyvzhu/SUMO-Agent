"""One-time traffic query upgrade. Preview by default. Use --apply while writers are idle."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def upgrade(state):
    """Limit changes to unfinished traffic tasks, including inactive session snapshots."""
    changed = False
    contexts = [state, *(session.get('context', {}) for session in state.get('sessions', []))]
    for context in contexts:
        for task in [context.get('active_task'), *context.get('paused_tasks', [])]:
            if not task or task.get('flow_id') != 'traffic_query':
                continue
            slots = task.get('slots', {})
            if slots.get('traffic_query_action') == 'summary':
                slots['traffic_query_action'] = 'vehicle_total'
                changed = True
            for item in task.get('interaction', {}).get('items', []):
                updates = item.get('updates', {})
                if updates.get('traffic_query_action') == 'summary':
                    updates['traffic_query_action'] = 'vehicle_total'
                    item.update(label='车辆总数', aliases=['车辆总数'])
                    changed = True
    return changed


async def migrate(engine, *, backup_dir, apply=False):
    originals, changes = [], []
    report = {'pending': 0, 'updated': 0}
    async with engine.begin() as conn:
        rows = await conn.execute(text(
            "SELECT user_id, state_json FROM dialogue_states WHERE state_json LIKE :key"
        ), {'key': '%traffic_query_action%'})
        for row in rows.mappings():
            state = json.loads(row['state_json'])
            if upgrade(state):
                originals.append(dict(row))
                changes.append(json.dumps(state, ensure_ascii=False))
        report['pending'] = len(changes)
        if not apply or not changes:
            return report

        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f'vehicle-total-{uuid4().hex}.json'
        with backup.open('x', encoding='utf8') as stream:
            json.dump(originals, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        report['backup'] = str(backup)
        for original, updated in zip(originals, changes, strict=True):
            # Refuse to overwrite any dialogue turn committed since the scan.
            result = await conn.execute(text(
                "UPDATE dialogue_states SET state_json=:updated "
                "WHERE user_id=:user_id AND BINARY state_json=BINARY :state_json"
            ), {**original, 'updated': updated})
            if result.rowcount != 1:
                raise RuntimeError('会话已变化，迁移已回滚，请重新预检。')
        report.update(pending=0, updated=len(changes))
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from backend.config.config import settings
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        result = await migrate(engine, backup_dir=root / 'workspace/migration-backups', apply=args.apply)
        print(json.dumps(result, ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
