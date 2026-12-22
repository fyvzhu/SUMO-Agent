"""Run with python -m scripts.migrate_agent_tasks [--apply --backup PATH]."""
import argparse
import asyncio
import json
import os
from copy import deepcopy
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from backend.config.config import settings
from backend.domain.task_context import TaskContext
from backend.domain.state import DialogueState
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.agent.skill_discovery import NETWORK, SKILLS
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL, METHOD_LABELS
from backend.skill_runtime.registry import task_spec
from backend.domain.confirmation import invalidate_confirmation


def migrate_traffic(task):
    if not task or task.get('kind') != 'traffic_generation' or task.get('skill') == TRAFFIC_SKILL:
        return
    slots = task.setdefault('slots', {})
    previous = task.get('skill')
    if previous:
        methods = {f"traffic-{m.replace('_', '-')}-generation-skill": m for m in METHOD_LABELS}
        if previous not in methods:
            raise ValueError('Unknown historical traffic Skill')
        method = methods[previous]
        if slots.setdefault('method', method) != method:
            raise ValueError('Historical traffic Skill and method disagree')
    if slots.get('method') is not None and slots['method'] not in METHOD_LABELS:
        raise ValueError('Unknown historical traffic method')
    restored = TaskContext.from_dict(task)
    restored.skill = TRAFFIC_SKILL
    invalidate_confirmation(restored)
    if restored.status in ('waiting_approval', 'waiting_user'):
        restored.status = 'active'
    task.update(restored.to_dict())


def migrate(document):
    result = deepcopy(document)
    containers = [result, *(s.get('context') or {} for s in result.get('sessions', []))]
    for container in containers:
        container.pop('active_system_task', None)
        for task in [container.get('active_task'), *container.get('paused_tasks', [])]:
            if not task or 'flow_id' not in task:
                migrate_traffic(task)
                continue
            kind = task.pop('flow_id')
            task_spec(kind)  # Reject unknown operations before making any writes.
            slots = task.get('slots', {})
            if kind == NETWORK:
                target = slots.get('network_type')
                skill = f'{target}-network-generation-skill' if target in ('simplified','real') else None
            else:
                skill = next(k for k, v in SKILLS.items() if v == kind)
            # Never carry a pending authorization or an upload token across versions.
            fields = {k:v for k,v in task.items() if k in TaskContext.__dataclass_fields__}
            fields.update(kind=kind, skill=skill, status='active' if task is container.get('active_task')
                          else 'suspended', interaction={}, payload={}, review={}, summary_fingerprint=None,
                          summary_turn_id=None, confirmed_fingerprint=None, action_request_id=None)
            task.clear()
            task.update(TaskContext(**fields).to_dict())
    for session in result.get('sessions', []):
        for turn in session.get('turns', []):
            migrate_traffic(turn.get('submitted'))
    DialogueState.from_dict(result)
    return result


async def main(apply, backup):
    engine = create_async_engine(settings.database_url)
    table = DialogueStateRecord.__table__
    try:
        async with engine.begin() as db:
            query = select(table.c.user_id, table.c.state_json)
            rows = (await db.execute(query.with_for_update() if apply else query)).all()
            before, after = {}, {}
            for key, raw in rows:
                old = json.loads(raw)
                new = migrate(old)
                if new != old:
                    before[key] = raw
                    after[key] = json.dumps(new, ensure_ascii=False)
            print('checked', len(rows), 'changed', len(after))
            if not apply or not after:
                return
            with backup.open('x', encoding='utf8') as stream:
                json.dump(before, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            if json.loads(backup.read_text(encoding='utf8')) != before:
                raise RuntimeError('Backup verification failed')
            for key, raw in after.items():
                await db.execute(table.update().where(table.c.user_id == key).values(state_json=raw))
                stored = await db.scalar(select(table.c.state_json).where(table.c.user_id == key))
                if stored != raw:
                    raise RuntimeError('Migration verification failed')
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup', type=Path)
    args = parser.parse_args()
    if args.apply and not args.backup:
        parser.error('--apply requires --backup PATH')
    asyncio.run(main(args.apply, args.backup))
