"""Offline resource conversion preserves files and current session boundaries."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from helpers import ROOT, test_database_url


class ResourceMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema='sumo_agent_test_resources_'+uuid4().hex[:12]
        url=test_database_url()
        self.admin=create_async_engine(url.set(database=None))
        async with self.admin.begin() as connection:
            await connection.execute(text('CREATE DATABASE `'+self.schema+'` CHARACTER SET utf8mb4'))
        self.addAsyncCleanup(self.drop_schema)
        self.engine=create_async_engine(url.set(database=self.schema))
        self.addAsyncCleanup(self.engine.dispose)
        from backend.persistence.models.base import Base
        from backend.persistence.models import dialogue_state_record, job_record, network_record
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name);self.output=self.root/'outputs';self.source=self.root/'workspace'
        self.owner=hashlib.sha256(b'Alice').hexdigest()
        self.id=uuid4().hex;self.job=uuid4().hex
        self.directory=self.source/self.owner/self.id;self.directory.mkdir(parents=True)
        self.net=b'<net><edge id="original"/></net>'
        (self.directory/'old.net.xml').write_bytes(self.net)
        (self.directory/'manifest.json').write_text(json.dumps({'user_id':'Alice','owner_id':self.owner,
            'network_id':self.id,'job_id':self.job,'parameters':{'network_type':'simplified'},
            'artifacts':{'network':'old.net.xml'}}),encoding='utf-8')
        self.original=(self.directory/'manifest.json').read_bytes()
        from backend.domain.state import DialogueState
        from backend.domain.task_context import TaskContext
        state=DialogueState('Alice');state.new_session();state.active_task=TaskContext('network_edit','collect')
        state._snapshot_session();self.state=state.to_dict();self.active=state.current_session_id
        async with self.engine.begin() as connection:
            await connection.execute(text('INSERT INTO dialogue_states(user_id,state_json) VALUES(:owner,:state)'),
                {'owner':self.owner,'state':json.dumps(self.state)})
            await connection.execute(text('INSERT INTO simulation_jobs(id,owner_id,request_key,request_id,network_id,status,progress,parameters_json,created_at,updated_at) '
                'VALUES(:job,:owner,:request,:request,:id,\'SUCCESS\',\'completed\',:parameters,NOW(),NOW())'),
                {'job':self.job,'owner':self.owner,'request':uuid4().hex,'id':self.id,'parameters':'{"network_type":"simplified"}'})
            await connection.execute(text('INSERT INTO simulation_networks(id,owner_id,job_id,status,parameters_json,metadata_json,artifacts_json,output_dir,created_at,updated_at) '
                'VALUES(:id,:owner,:job,\'SUCCESS\',:parameters,:metadata,:artifacts,:directory,NOW(),NOW())'),
                {'id':self.id,'owner':self.owner,'job':self.job,'parameters':'{"network_type":"simplified"}',
                 'metadata':json.dumps({'user_id':'Alice','validated':True}),
                 'artifacts':'{"network":"old.net.xml","metadata":"manifest.json","log":"manifest.json"}',
                 'directory':str(self.directory)})

    async def drop_schema(self):
        self.assertRegex(self.schema,r'^sumo_agent_test_resources_[a-f0-9]{12}$')
        try:
            async with self.admin.begin() as connection:
                await connection.execute(text('DROP DATABASE `'+self.schema+'`'))
        finally:await self.admin.dispose()

    def module(self):
        path=ROOT/'scripts/migrate_resources.py'
        spec=importlib.util.spec_from_file_location('resource_migration',path)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module

    async def test_preview_apply_download_and_repeat_preserve_active_context(self):
        migrate=self.module().migrate_resources
        backup=self.root/'backups'
        preview=await migrate(self.engine,output_root=self.output,source_roots=[self.source],backup_directory=backup)
        self.assertEqual(1,preview['resources_changed']);self.assertFalse(self.output.exists());self.assertFalse(backup.exists())
        applied=await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=backup)
        self.assertEqual(1,applied['resources_changed'])
        from backend.simulation.jobs import NetworkJobManager
        manager=NetworkJobManager(async_sessionmaker(self.engine,expire_on_commit=False),self.output,None)
        async with self.engine.connect() as connection:
            state=json.loads((await connection.execute(text('SELECT state_json FROM dialogue_states'))).scalar_one())
            row=(await connection.execute(text('SELECT parameters_json,output_dir FROM simulation_networks'))).one()
            job=json.loads((await connection.execute(text('SELECT parameters_json FROM simulation_jobs'))).scalar_one())
        sid=json.loads(row.parameters_json)['session_id']
        self.assertNotEqual(self.active,sid);self.assertEqual(self.active,state['current_session_id'])
        self.assertEqual(self.state['active_task'],state['active_task'])
        self.assertEqual({},next(s for s in state['sessions'] if s['session_id']==sid)['context'])
        self.assertEqual(sid,job['session_id'])
        self.assertEqual([],await manager.list_networks('Alice',session_id=self.active))
        self.assertEqual(1,len(await manager.list_networks('Alice',session_id=sid)))
        self.assertEqual([],await manager.list_networks('Bob',session_id=sid))
        self.assertEqual(self.net,(await manager.artifact('Alice',self.id,'network')).read_bytes())
        self.assertEqual(self.net,(self.directory/'old.net.xml').read_bytes())
        self.assertEqual(self.original,(self.directory/'manifest.json').read_bytes())
        self.assertEqual(3,len(Path(row.output_dir).relative_to(self.output).parts))
        snapshots=list(backup.glob('*.json'));self.assertEqual(1,len(snapshots))
        again=await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=backup)
        self.assertEqual(0,again['resources_changed']);self.assertEqual(snapshots,list(backup.glob('*.json')))

    async def test_marked_archive_is_reused_and_path_conflicts_fail_before_writes(self):
        migrate=self.module().migrate_resources;backup=self.root/'backups'
        with self.assertRaisesRegex(ValueError,'trusted|outside'):
            await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.root/'elsewhere'],backup_directory=backup)
        self.assertFalse(backup.exists());self.assertFalse(self.output.exists())
        state=json.loads(json.dumps(self.state));state['sessions'].insert(0,{
            'session_id':'original-archive','started_at':1,'last_activity_at':1,'closed_at':None,
            'title':'旧资源','turns':[],'context':{},'legacy_resources':True})
        async with self.engine.begin() as connection:
            await connection.execute(text('UPDATE dialogue_states SET state_json=:state'),{'state':json.dumps(state)})
        await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=backup)
        async with self.engine.connect() as connection:
            state=json.loads((await connection.execute(text('SELECT state_json FROM dialogue_states'))).scalar_one())
            params=json.loads((await connection.execute(text('SELECT parameters_json FROM simulation_networks'))).scalar_one())
        self.assertEqual('original-archive',params['session_id'])
        self.assertEqual(2,len(state['sessions']));self.assertNotIn('legacy_resources',state['sessions'][0])

    async def test_copy_failure_rolls_back_new_targets_without_changing_database_or_sources(self):
        from unittest.mock import patch
        migration=self.module();original_open=Path.open
        def fail_copy(path,*args,**kwargs):
            if args and args[0]=='xb' and path.name=='old.net.xml':
                raise OSError('Injected output failure')
            return original_open(path,*args,**kwargs)
        with patch.object(Path,'open',fail_copy),self.assertRaises(OSError):
            await migration.migrate_resources(self.engine,apply=True,output_root=self.output,
                source_roots=[self.source],backup_directory=self.root/'backups')
        async with self.engine.connect() as connection:
            directory=(await connection.execute(text('SELECT output_dir FROM simulation_networks'))).scalar_one()
        self.assertEqual(str(self.directory),directory)
        self.assertEqual(self.net,(self.directory/'old.net.xml').read_bytes())
        self.assertEqual([],list(self.output.glob('*/*/output_*')))

    async def test_bound_custom_directory_keeps_location_and_is_idempotent(self):
        from backend.simulation.output_paths import OutputStore
        from backend.simulation.jobs import NetworkJobManager
        directory,binding=OutputStore(self.output).allocate_custom('Alice',str(self.root/'custom'),self.id)
        original_net=self.net
        (directory/'old.net.xml').write_bytes(original_net)
        manifest={'owner_id':self.owner,'user_id':'Alice','network_id':self.id,'job_id':self.job,
                  'run_stamp':binding['run_stamp']}
        (directory/binding['manifest_name']).write_text(json.dumps(manifest),encoding='utf-8')
        artifacts={'network':'old.net.xml','metadata':binding['manifest_name'],'log':binding['manifest_name']}
        async with self.engine.begin() as connection:
            await connection.execute(text('UPDATE simulation_networks SET output_dir=:directory,metadata_json=:metadata,artifacts_json=:artifacts'),
                {'directory':str(directory),'metadata':json.dumps({'user_id':'Alice','_output_binding':binding}),
                 'artifacts':json.dumps(artifacts)})
        migrate=self.module().migrate_resources
        result=await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=self.root/'backups')
        self.assertEqual(0,result['directories_copied']);self.assertEqual(1,result['resources_changed'])
        manager=NetworkJobManager(async_sessionmaker(self.engine,expire_on_commit=False),self.output,None)
        self.assertEqual(original_net,(await manager.artifact('Alice',self.id,'network')).read_bytes())
        async with self.engine.connect() as connection:
            target=(await connection.execute(text('SELECT output_dir FROM simulation_networks'))).scalar_one()
        self.assertEqual(str(directory),target)
        repeat=await migrate(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=self.root/'backups')
        self.assertEqual(0,repeat['resources_changed'])

    async def test_saved_manifest_recovers_identity_when_old_dialogue_was_deleted(self):
        async with self.engine.begin() as connection:
            await connection.execute(text('DELETE FROM dialogue_states WHERE user_id=:owner'),{'owner':self.owner})
            await connection.execute(text('UPDATE simulation_networks SET metadata_json=\'{}\''))
        migration=self.module()
        await migration.migrate_resources(self.engine,apply=True,output_root=self.output,source_roots=[self.source],backup_directory=self.root/'backups')
        async with self.engine.connect() as connection:
            state=json.loads((await connection.execute(text('SELECT state_json FROM dialogue_states'))).scalar_one())
        self.assertEqual('Alice',state['user_id'])
        self.assertIsNone(state['current_session_id'])
        self.assertEqual(1,len(state['sessions']))
        self.assertEqual({},state['sessions'][0]['context'])
