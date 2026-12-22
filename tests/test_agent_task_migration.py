"""Use the runner's throwaway database for preview, backup, apply and idempotence."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from helpers import JobCase, test_database_url
from backend.domain.state import DialogueState
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key
from scripts import migrate_agent_tasks as migration


class TaskMigrationTests(JobCase):
    async def test_preview_apply_and_verify(self):
        state=DialogueState('migration-test')
        state.new_session()
        old=state.to_dict()
        old['active_task']=dict(flow_id='real_network_generation',step_id='confirm',
                                slots=dict(network_type='simplified',nx=4),
                                interaction={'id':'stale'},action_request_id='stale')
        old['sessions'][0]['context']=dict(active_task=old['active_task'],
                                             paused_tasks=[dict(flow_id='traffic_query')])
        raw=json.dumps(old)
        key=owner_key(state.user_id)
        async with self.sessions() as db:
            db.add(DialogueStateRecord(user_id=key,state_json=raw))
            await db.commit()

        async def stored():
            async with self.sessions() as db:
                return (await db.get(DialogueStateRecord,key)).state_json

        backup=self.root/'agent-drafts.json'
        with patch.object(migration,'settings',SimpleNamespace(database_url=test_database_url())):
            await migration.main(False,None)
            self.assertEqual(raw,await stored())
            backup.write_text('protected',encoding='utf8')
            with self.assertRaises(FileExistsError):
                await migration.main(True,backup)
            self.assertEqual(raw,await stored())
            self.assertEqual('protected',backup.read_text(encoding='utf8'))
            backup=self.root/'verified-backup.json'
            await migration.main(True,backup)
            self.assertEqual(raw,json.loads(backup.read_text(encoding='utf8'))[key])
            result=await stored()
            migrated=DialogueState.from_dict(json.loads(result))
            self.assertFalse(migrated.active_task.interaction)
            self.assertIsNone(migrated.active_task.action_request_id)
            self.assertEqual(4,migrated.active_task.slots['nx'])
            self.assertEqual('traffic-query-skill',migrated.sessions[0].context['paused_tasks'][0]['skill'])
            await migration.main(True,backup)
            self.assertEqual(result,await stored())
