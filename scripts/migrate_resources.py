"""Offline resource/session conversion; preview by default, never a runtime alias.

Run identity migration first. Stop the application before --apply. Original
resource files are retained; a snapshot records SQL and manifest values before
updates. Only explicitly trusted roots or verified custom bindings are read.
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
import re
import sys
import time
from uuid import uuid4

from sqlalchemy import text

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def encoded(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':'))


def replace_text(path,content):
    temporary=path.with_name('.migration-'+uuid4().hex+'.tmp')
    try:
        with temporary.open('x',encoding='utf-8') as stream:
            stream.write(content);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def identity(value,owner):
    if not isinstance(value,str) or not value.strip() or len(value)>128:
        raise ValueError('Resource requires a canonical user identity; run identity migration first')
    if hashlib.sha256(value.encode()).hexdigest()!=owner:
        raise ValueError('Resource identity does not match its owner')
    return value


def safe_session(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',value):
        raise ValueError('Invalid resource session identifier')
    return value


def relative_file(value):
    if (not isinstance(value,str) or not value or Path(value).is_absolute()
            or PureWindowsPath(value).drive or PureWindowsPath(value).root
            or '..' in Path(value).parts or '..' in PureWindowsPath(value).parts):
        raise ValueError('Artifact path is outside its resource directory')
    # Both separators are interpreted consistently when validating saved data.
    return Path(value.replace('\\','/'))


def canonical(directory,output_root,owner,session_id):
    if not directory.is_relative_to(output_root):return False
    parts=directory.relative_to(output_root).parts
    return (len(parts)==3 and parts[0].endswith('__'+owner[:12]) and parts[1]==session_id
            and re.fullmatch(r'output_\d{8}_\d{6}_\d{6}',parts[2]) is not None)


def archive(state,owner):
    marked=[s for s in state['sessions'] if s.get('legacy_resources') is True]
    if len(marked)>1:raise ValueError('Multiple old resource archives require an explicit decision')
    if marked:return safe_session(marked[0]['session_id'])
    sid='migration_'+owner[:20]
    previous=next((s for s in state['sessions'] if s['session_id']==sid),None)
    if previous is not None:
        if previous.get('title')!='迁移归档' or previous.get('context'):
            raise ValueError('Migration archive session conflicts with an existing session')
        return sid
    now=time.time()
    state['sessions'].insert(0,{'session_id':sid,'started_at':now,'last_activity_at':now,
        'closed_at':None,'title':'迁移归档','turns':[],'context':{}})
    return sid


def manifest_content(row,metadata,parameters,artifacts,manifest):
    if manifest.get('owner_id',row['owner_id'])!=row['owner_id']:
        raise ValueError('Manifest belongs to another resource owner')
    for field,expected in (('network_id',row['id']),('job_id',row['job_id'])):
        if field in manifest and manifest[field]!=expected:
            raise ValueError('Manifest resource identity conflicts with its database record')
    user=identity(metadata['user_id'],row['owner_id'])
    old=manifest.get('user_id',manifest.get('sender_id',user))
    if old!=user:raise ValueError('Manifest user differs from its resource owner')
    result=copy.deepcopy(manifest)
    result.pop('sender_id',None)
    result.update(user_id=user,owner_id=row['owner_id'],network_id=row['id'],job_id=row['job_id'],
                  session_id=parameters['session_id'],parameters=parameters,artifacts=artifacts)
    return result


def file_plan(directory,artifacts,status,manifest_name):
    files={}
    if directory.exists():
        for source in directory.rglob('*'):
            if source.is_symlink() or source.resolve()!=source:
                raise ValueError('Resource files must not contain symbolic links')
            if source.is_file():
                relative=source.relative_to(directory).as_posix()
                files[relative]={'source':str(source),'sha256':hashlib.sha256(source.read_bytes()).hexdigest()}
    elif status=='SUCCESS':raise ValueError('A successful resource directory is missing')
    mapping={}
    for kind,value in artifacts.items():
        relative=relative_file(value).as_posix()
        if status=='SUCCESS' and relative not in files:
            raise ValueError('A successful resource artifact is missing')
        mapping[kind]='manifest.json' if relative==manifest_name else Path(relative).name
        if relative in files:
            item=files.pop(relative)
            destination=mapping[kind]
            if destination in files and files[destination]['source']!=item['source']:
                raise ValueError('Artifact basename conflicts with another saved file')
            files[destination]=item
    return files,mapping


async def migrate_resources(engine,*,output_root,source_roots,backup_directory=None,apply=False):
    """Preflight the complete conversion before copying or SQL writes."""
    from backend.domain.state import DialogueState
    from backend.simulation.output_paths import OutputStore
    output_root=Path(output_root).resolve()
    roots=[Path(root).resolve() for root in source_roots]+[output_root]
    async with engine.connect() as connection:
        states=[dict(r) for r in (await connection.execute(text('SELECT user_id,state_json FROM dialogue_states'))).mappings()]
        networks=[dict(r) for r in (await connection.execute(text('SELECT * FROM simulation_networks'))).mappings()]
        jobs=[dict(r) for r in (await connection.execute(text('SELECT * FROM simulation_jobs'))).mappings()]
    originals={r['user_id']:r for r in states}
    documents={owner:json.loads(row['state_json']) for owner,row in originals.items()}
    for owner,document in documents.items():identity(document.get('user_id'),owner)
    jobs_by_id={r['id']:r for r in jobs}
    plans=[];store=OutputStore(output_root)
    for row in networks:
        metadata=json.loads(row['metadata_json']);parameters=json.loads(row['parameters_json'])
        artifacts=json.loads(row['artifacts_json']);owner=row['owner_id']
        if not re.fullmatch(r'[a-f0-9]{64}',owner):raise ValueError('Invalid resource owner digest')
        known_user=metadata.get('user_id') or documents.get(owner,{}).get('user_id')
        if known_user is not None:identity(known_user,owner)
        source=Path(row['output_dir'])
        if not source.is_absolute() or source.is_symlink() or source.resolve()!=source:
            raise ValueError('Source directory must be a canonical non-symlink path')
        binding=metadata.get('_output_binding')
        if binding is not None:
            store.resolve(owner,row['id'],str(source),binding)
        elif not any(source.is_relative_to(root) for root in roots):
            raise ValueError('Resource directory is outside the trusted migration roots')
        else:
            # A trusted root is not enough: require its owner/resource layout.
            valid_old=any(source==root/owner/row['id'] for root in roots)
            valid_run=(source.is_relative_to(output_root)
                and len(source.relative_to(output_root).parts) in {2,3}
                and source.relative_to(output_root).parts[0].endswith('__'+owner[:12])
                and re.fullmatch(r'output_\d{8}_\d{6}_\d{6}',source.name))
            if not valid_old and not valid_run:raise ValueError('Source directory has no verified owner layout')
        sid=parameters.get('session_id')
        if sid is not None:
            safe_session(sid)
            if binding is not None or canonical(source,output_root,owner,sid):
                continue
        if known_user is None:
            candidate=source/relative_file(artifacts.get('metadata') or (binding or {}).get('manifest_name','manifest.json'))
            if candidate.is_symlink() or candidate.resolve()!=candidate:
                raise ValueError('Manifest identity source is not a regular owned path')
            if candidate.is_file():
                saved=json.loads(candidate.read_text(encoding='utf-8'))
                if saved.get('owner_id',owner)!=owner:raise ValueError('Manifest belongs to another owner')
                known_user=saved.get('user_id') or saved.get('sender_id')
        user=identity(known_user,owner)
        metadata['user_id']=user
        if sid is None:
            if owner not in documents:
                documents[owner]=DialogueState(user).to_dict()
            sid=archive(documents[owner],owner)
            parameters['session_id']=sid
        safe_session(sid)
        job=jobs_by_id.get(row['job_id'])
        if job is None or job['owner_id']!=owner or job['network_id']!=row['id']:
            raise ValueError('Resource job ownership is inconsistent')
        job_parameters=json.loads(job['parameters_json'])
        if job_parameters.get('session_id') not in {None,sid}:
            raise ValueError('Resource job session conflicts with its network')
        job_parameters['session_id']=sid
        filename=relative_file(artifacts.get('metadata') or (binding or {}).get('manifest_name','manifest.json')).as_posix()
        manifest_path=source/filename
        if manifest_path.is_symlink() or manifest_path.resolve()!=manifest_path:
            raise ValueError('Manifest path must be a regular owned path')
        original_manifest=manifest_path.read_text(encoding='utf-8') if manifest_path.is_file() else None
        if original_manifest is None and row['status']=='SUCCESS':raise ValueError('Successful resource manifest is missing')
        before=json.loads(original_manifest) if original_manifest else {}
        if binding:
            files={};new_artifacts=artifacts;target=source;new_manifest=filename
        else:
            files,new_artifacts=file_plan(source,artifacts,row['status'],filename)
            from backend.infrastructure.artifacts import now_shanghai,STAMP_FORMAT
            label=re.sub(r'[^\w-]+','_',user,flags=re.UNICODE).strip('_.-')[:40] or 'user'
            target=output_root/(label+'__'+owner[:12])/sid/('output_'+now_shanghai().strftime(STAMP_FORMAT))
            if target.exists():raise ValueError('Migration target already exists; retry preview')
            if target.resolve()!=target or not target.is_relative_to(output_root):raise ValueError('Migration target escaped output root')
            new_manifest='manifest.json'
        manifest=manifest_content(row,metadata,parameters,new_artifacts,before)
        plans.append({'row':row,'job':job,'metadata':metadata,'parameters':parameters,'job_parameters':job_parameters,
            'artifacts':new_artifacts,'source':source,'target':target,'files':files,'manifest_name':new_manifest,
            'manifest':manifest,'original_manifest':original_manifest,'old_manifest_path':str(manifest_path),
            'in_place':binding is not None})
    for document in documents.values():
        for session in document.get('sessions',[]):session.pop('legacy_resources',None)
    state_changes={owner:document for owner,document in documents.items()
        if owner not in originals or encoded(document)!=encoded(json.loads(originals[owner]['state_json']))}
    report={'mode':'apply' if apply else 'preview','resources_checked':len(networks),
            'resources_changed':len(plans),'states_changed':len(state_changes),
            'directories_copied':sum(not p['in_place'] for p in plans)}
    if not apply or not(plans or state_changes):return report
    if backup_directory is None:raise ValueError('Applying requires a backup directory')
    backup=Path(backup_directory).resolve();backup.mkdir(parents=True,exist_ok=True)
    snapshot=backup/('resources_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_')+uuid4().hex+'.json')
    raw={'states':states,'networks':networks,'jobs':jobs,'plans':[{k:str(v) if isinstance(v,Path) else v
        for k,v in p.items() if k not in {'row','job'}} for p in plans]}
    descriptor=os.open(snapshot,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(descriptor,'w',encoding='utf-8') as stream:
        stream.write(json.dumps(raw,ensure_ascii=False,default=str));stream.flush();os.fsync(stream.fileno())
    created=[];written=[];replaced=[]
    try:
        for plan in plans:
            target=plan['target']
            if not plan['in_place']:
                target.parent.mkdir(parents=True,exist_ok=True)
                if target.parent.resolve()!=target.parent:raise ValueError('Migration target parent changed')
                target.mkdir(exist_ok=False);created.append(target)
                for relative,item in plan['files'].items():
                    destination=target/relative_file(relative)
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    if hashlib.sha256(Path(item['source']).read_bytes()).hexdigest()!=item['sha256']:
                        raise ValueError('Source changed after preview')
                    with destination.open('xb') as stream:
                        written.append(destination)
                        stream.write(Path(item['source']).read_bytes())
                    if hashlib.sha256(destination.read_bytes()).hexdigest()!=item['sha256']:
                        raise ValueError('Copied resource checksum mismatch')
            manifest=target/plan['manifest_name']
            if plan['in_place'] and manifest.read_text(encoding='utf-8')!=plan['original_manifest']:
                raise ValueError('Custom manifest changed after preview')
            replace_text(manifest,encoded(plan['manifest']))
            if plan['in_place']:replaced.append(plan)
            elif manifest not in written:written.append(manifest)
        async with engine.begin() as connection:
            for owner,document in state_changes.items():
                if owner in originals:
                    result=await connection.execute(text('UPDATE dialogue_states SET state_json=:new WHERE user_id=:owner AND state_json=:old'),
                        {'new':encoded(document),'owner':owner,'old':originals[owner]['state_json']})
                else:
                    result=await connection.execute(text('INSERT INTO dialogue_states(user_id,state_json) VALUES(:owner,:new)'),
                        {'owner':owner,'new':encoded(document)})
                if result.rowcount!=1:raise ValueError('State changed after preview; stop the application and retry')
            for p in plans:
                row=p['row'];job=p['job']
                result=await connection.execute(text('UPDATE simulation_networks SET output_dir=:target,parameters_json=:parameters,'
                    'metadata_json=:metadata,artifacts_json=:artifacts WHERE id=:id AND output_dir=:old_directory '
                    'AND parameters_json=:old_parameters AND metadata_json=:old_metadata AND artifacts_json=:old_artifacts'),
                    {'id':row['id'],'target':str(p['target']),'parameters':encoded(p['parameters']),
                     'metadata':encoded(p['metadata']),'artifacts':encoded(p['artifacts']),'old_directory':row['output_dir'],
                     'old_parameters':row['parameters_json'],'old_metadata':row['metadata_json'],'old_artifacts':row['artifacts_json']})
                if result.rowcount!=1:raise ValueError('Resource changed after preview; stop the application and retry')
                result=await connection.execute(text('UPDATE simulation_jobs SET parameters_json=:new WHERE id=:id AND parameters_json=:old'),
                    {'id':job['id'],'new':encoded(p['job_parameters']),'old':job['parameters_json']})
                if result.rowcount!=1:raise ValueError('Job changed after preview; stop the application and retry')
    except BaseException:
        for p in replaced:
            replace_text(p['target']/p['manifest_name'],p['original_manifest'])
        for path in reversed(written):
            if path.resolve()==path and path.is_relative_to(output_root):path.unlink(missing_ok=True)
        for target in reversed(created):
            if target.resolve()==target and target.is_relative_to(output_root):
                # Remove only empty directories; never recursively delete a
                # file introduced by another writer after this task began.
                for child in sorted((p for p in target.rglob('*') if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
                    if child.resolve()==child:
                        try:child.rmdir()
                        except OSError:pass
                try:target.rmdir()
                except OSError:pass
        raise
    report['snapshot']=str(snapshot)
    return report


async def main(options):
    from backend.config.config import settings
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    url=make_url(os.environ.get('MIGRATION_DATABASE_URL') or settings.database_url)
    if (url.drivername!='mysql+aiomysql' or not url.database
            or url.database in {'mysql','sys','information_schema','performance_schema','commerce','customer_service'}):
        raise ValueError('Use a dedicated SUMO Agent MySQL database')
    engine=create_async_engine(url,echo=False)
    try:
        report=await migrate_resources(engine,apply=options.apply,output_root=options.output_root or settings.output_root,
            source_roots=options.source_root or [ROOT/'workspace'],backup_directory=options.backup_dir)
        print(json.dumps(report,ensure_ascii=False))
    finally:await engine.dispose()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--output-root',type=Path)
    parser.add_argument('--source-root',type=Path,action='append')
    parser.add_argument('--backup-dir',type=Path,default=ROOT/'workspace/migration-backups')
    try:asyncio.run(main(parser.parse_args()))
    except Exception as exc:
        print('Resource migration failed: '+type(exc).__name__+'. Check trusted inputs while the application is stopped.',file=sys.stderr)
        raise SystemExit(1)
