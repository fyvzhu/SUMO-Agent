"""Only live traffic query state changes. Network queries and transcripts are immutable."""
import json
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from helpers import test_database_url
from scripts.migrate_vehicle_total import migrate


class VehicleTotalMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_apply_backup_and_idempotence(self):
        engine = create_async_engine(test_database_url(), pool_size=1, max_overflow=0)
        self.addAsyncCleanup(engine.dispose)
        task = {'flow_id': 'traffic_query', 'slots': {'traffic_query_action': 'summary'},
                'resources': {'source_network': 'not-a-query'}}
        menu = {'flow_id': 'traffic_query', 'interaction': {'items': [
            {'updates': {'traffic_query_action': 'summary'}, 'label': '车流基本信息', 'aliases': ['车流基本信息']},
            {'updates': {'traffic_query_action': 'vehicle_types'}, 'label': '车型分布'}]}}
        network = {'flow_id': 'network_query', 'slots': {'query_action': 'summary'}}
        source = {'active_task': task, 'paused_tasks': [network],
                  'sessions': [{'context': {'paused_tasks': [task], 'active_task': menu},
                                'turns': [{'text': 'summary', 'traffic_query_action': 'summary'}]}]}
        raw = json.dumps(source, ensure_ascii=False)
        async with engine.begin() as conn:
            await conn.execute(text('CREATE TEMPORARY TABLE dialogue_states (user_id VARCHAR(128) PRIMARY KEY, state_json LONGTEXT)'))
            await conn.execute(text('INSERT INTO dialogue_states VALUES ("test", :raw)'), {'raw': raw})

        async def read():
            async with engine.connect() as conn:
                return (await conn.execute(text('SELECT state_json FROM dialogue_states'))).scalar_one()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(1, (await migrate(engine, backup_dir=root))['pending'])
            self.assertEqual(raw, await read())
            self.assertFalse(list(root.iterdir()))
            report = await migrate(engine, backup_dir=root, apply=True)
            self.assertEqual(1, report['updated'])
            self.assertEqual(raw, json.loads(Path(report['backup']).read_text(encoding='utf8'))[0]['state_json'])
            result = json.loads(await read())
            session = result['sessions'][0]
            self.assertEqual(session['turns'], source['sessions'][0]['turns'])
            self.assertEqual([network], result['paused_tasks'])
            for updated in (result['active_task'], session['context']['paused_tasks'][0]):
                self.assertEqual('vehicle_total', updated['slots']['traffic_query_action'])
                self.assertEqual(task['resources'], updated['resources'])
            items = session['context']['active_task']['interaction']['items']
            self.assertEqual('vehicle_total', items[0]['updates']['traffic_query_action'])
            self.assertEqual('车辆总数', items[0]['label'])
            self.assertNotIn('车流基本信息', items[0]['aliases'])
            self.assertEqual('vehicle_types', items[1]['updates']['traffic_query_action'])
            self.assertEqual(0, (await migrate(engine, backup_dir=root, apply=True))['updated'])
            self.assertEqual(1, len(list(root.iterdir())))
