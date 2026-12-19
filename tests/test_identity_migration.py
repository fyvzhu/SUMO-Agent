"""One-time conversion keeps data and ownership without runtime aliases."""
import copy
import hashlib
import importlib.util
import unittest


class IdentityMigrationUnitTests(unittest.TestCase):
    def migration(self):
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'migrate_user_identity.py'
        self.assertTrue(path.is_file(), 'An explicit checked data migration is required')
        spec = importlib.util.spec_from_file_location('identity_migration', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_state_conversion_keeps_sessions_tasks_and_user_supplied_attributes(self):
        migration = self.migration()
        source = {'sender_id': 'Alice', 'active_task': {'slots': {'sender_id': 'user data'}},
                  'paused_tasks': [{'flow_id': 'network_edit'}], 'sessions': [
                      {'session_id': 'a', 'context': {'focused_object': {'id': 'n1'}},
                       'turns': [{'user_message': {'sender_id': 'Alice', 'text': 'hello'}, 'bot_messages': []}]}]}
        original = copy.deepcopy(source)
        target = migration.convert_state(source, hashlib.sha256(b'Alice').hexdigest())
        self.assertEqual(original, source)
        self.assertEqual('Alice', target['user_id'])
        self.assertEqual('Alice', target['sessions'][0]['turns'][0]['user_message']['user_id'])
        self.assertNotIn('sender_id', target)
        self.assertEqual({'slots': {'sender_id': 'user data'}}, target['active_task'])
        self.assertEqual(original['paused_tasks'], target['paused_tasks'])
        self.assertEqual(target, migration.convert_state(target, hashlib.sha256(b'Alice').hexdigest()))

    def test_wrong_owner_or_conflicting_identity_is_rejected_before_writing(self):
        migration = self.migration()
        owner = hashlib.sha256(b'Alice').hexdigest()
        for payload in ({'sender_id': 'Bob'}, {'sender_id': 'Alice', 'user_id': 'Bob'},
                        {'sender_id': 'Alice', 'sessions': [{'turns': [{'user_message': {'sender_id': 'Bob'}}]}]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                migration.convert_state(payload, owner)


class IdentityMigrationMysqlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import json
        from pathlib import Path
        import tempfile
        from uuid import uuid4
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        from helpers import test_database_url

        url = test_database_url()
        self.schema = 'sumo_agent_test_identity_' + uuid4().hex[:12]
        self.admin = create_async_engine(url.set(database=None))
        async with self.admin.begin() as connection:
            await connection.execute(text('CREATE DATABASE `' + self.schema + '` CHARACTER SET utf8mb4'))
        self.addAsyncCleanup(self.cleanup_database)
        self.engine = create_async_engine(url.set(database=self.schema))
        self.addAsyncCleanup(self.engine.dispose)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.output = self.directory / 'outputs'
        self.output.mkdir()
        self.owner = hashlib.sha256(b'Alice').hexdigest()
        self.document = {'sender_id': 'Alice', 'active_task': {'flow_id': 'network_edit'},
                         'paused_tasks': [{'flow_id': 'real_network_generation'}],
                         'sessions': [{'session_id': 's1', 'turns': [{'user_message': {'sender_id': 'Alice'}, 'bot_messages': []}]}]}
        self.manifest = self.output / 'manifest.json'
        self.manifest.write_text(json.dumps({'sender_id': 'Alice', 'owner_id': self.owner, 'validated': True}), encoding='utf-8')
        async with self.engine.begin() as connection:
            await connection.execute(text('CREATE TABLE dialogue_states (sender_id VARCHAR(128) PRIMARY KEY, state_json LONGTEXT NOT NULL)'))
            await connection.execute(text('CREATE TABLE simulation_networks (id VARCHAR(36) PRIMARY KEY, owner_id VARCHAR(64), metadata_json LONGTEXT, artifacts_json LONGTEXT, output_dir TEXT, status VARCHAR(16))'))
            await connection.execute(text('INSERT INTO dialogue_states VALUES (:owner,:state)'), {'owner': self.owner, 'state': json.dumps(self.document)})
            await connection.execute(text('INSERT INTO simulation_networks VALUES (:id,:owner,:metadata,:artifacts,:directory,:status)'),
                                     {'id': 'n1', 'owner': self.owner, 'metadata': json.dumps({'sender_id': 'Alice'}),
                                      'artifacts': json.dumps({'metadata': 'manifest.json'}), 'directory': str(self.output), 'status': 'SUCCESS'})
        self.migration = IdentityMigrationUnitTests.migration(self)

    async def cleanup_database(self):
        from sqlalchemy import text
        import re
        self.assertRegex(self.schema, r'^sumo_agent_test_identity_[a-f0-9]{12}$')
        try:
            async with self.admin.begin() as connection:
                await connection.execute(text('DROP DATABASE `' + self.schema + '`'))
        finally:
            await self.admin.dispose()

    async def columns(self):
        from sqlalchemy import inspect
        async with self.engine.connect() as connection:
            return await connection.run_sync(lambda conn: [column['name'] for column in inspect(conn).get_columns('dialogue_states')])

    async def test_preview_is_read_only_and_apply_keeps_state_and_owner_hash(self):
        import json
        from sqlalchemy import text

        backup = self.directory / 'backups'
        original_manifest = self.manifest.read_bytes()
        preview = await self.migration.migrate_identity(self.engine, output_roots=[self.output], backup_directory=backup)
        self.assertEqual('preview', preview['mode'])
        self.assertEqual(1, preview['states_changed'])
        self.assertEqual(['sender_id', 'state_json'], await self.columns())
        self.assertFalse(backup.exists())
        self.assertEqual(original_manifest, self.manifest.read_bytes())
        applied = await self.migration.migrate_identity(self.engine, apply=True, output_roots=[self.output], backup_directory=backup)
        self.assertEqual('apply', applied['mode'])
        self.assertEqual(['user_id', 'state_json'], await self.columns())
        async with self.engine.connect() as connection:
            row = (await connection.execute(text('SELECT user_id,state_json FROM dialogue_states'))).one()
            metadata = (await connection.execute(text('SELECT metadata_json FROM simulation_networks'))).scalar_one()
        self.assertEqual(self.owner, row.user_id)
        state = json.loads(row.state_json)
        self.assertEqual('Alice', state['user_id'])
        self.assertEqual(self.document['active_task'], state['active_task'])
        self.assertEqual(self.document['paused_tasks'], state['paused_tasks'])
        self.assertEqual({'user_id': 'Alice'}, json.loads(metadata))
        self.assertEqual('Alice', json.loads(self.manifest.read_text(encoding='utf-8'))['user_id'])
        snapshots = list(backup.glob('*.json'))
        self.assertEqual(1, len(snapshots))
        before = json.loads(snapshots[0].read_text(encoding='utf-8'))
        self.assertEqual(self.document, json.loads(before['states'][0]['state_json']))
        repeat = await self.migration.migrate_identity(self.engine, apply=True, output_roots=[self.output], backup_directory=backup)
        self.assertFalse(repeat['rename_column'])
        self.assertEqual(0, repeat['states_changed'])
        self.assertEqual(0, repeat['resources_changed'])
        self.assertEqual(0, repeat['manifests_changed'])
        self.assertEqual(snapshots, list(backup.glob('*.json')))

    async def test_invalid_owner_and_untrusted_output_fail_before_any_write(self):
        import json
        from sqlalchemy import text

        backup = self.directory / 'backups'
        with self.assertRaisesRegex(ValueError, 'outside'):
            await self.migration.migrate_identity(self.engine, apply=True, output_roots=[self.directory / 'elsewhere'], backup_directory=backup)
        self.assertFalse(backup.exists())
        self.assertEqual(['sender_id', 'state_json'], await self.columns())
        async with self.engine.begin() as connection:
            await connection.execute(text('UPDATE dialogue_states SET state_json=:state'), {'state': json.dumps({'sender_id': 'Bob'})})
        with self.assertRaisesRegex(ValueError, 'owner'):
            await self.migration.migrate_identity(self.engine, apply=True, output_roots=[self.output], backup_directory=backup)
        self.assertFalse(backup.exists())
        self.assertEqual(['sender_id', 'state_json'], await self.columns())
