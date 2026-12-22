"""Reuse service lifecycle helpers and isolated DB allocation, never user servers."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from uuid import uuid4
from run_places_isolated import ready,stop,allocate,ROOT


async def seed(url,name):
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from backend.persistence.models.base import Base
    from backend.persistence.models.network_record import NetworkRecord
    from backend.persistence.models.dialogue_state_record import DialogueStateRecord
    from backend.skill_runtime.runtime import SkillRuntime
    from backend.simulation.jobs import NetworkJobManager
    engine=create_async_engine(url)
    async with engine.begin() as connection: await connection.run_sync(Base.metadata.create_all)
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60)
    manager=NetworkJobManager(sessions,ROOT/'outputs/diagnostics'/name,runtime)
    await manager.start()
    cases=[]
    try:
        for operation in ('set_speed','delete_edges','set_lane_count','set_permissions','set_oneway','set_connections','crop','add_edge'):
            owner='live-ops-'+operation+'-'+uuid4().hex[:7]
            from backend.domain.state import DialogueState
            from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
            state=DialogueState(owner);sid=state.new_session().session_id
            async with sessions() as session:await DialogueStateRepository(session).save(state)
            job=await manager.submit_network(owner,{'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':2},uuid4().hex,session_id=sid)
            await manager._tasks[job['id']]
            path=await manager.artifact(owner,job['network_id'],'network')
            root=ET.parse(path).getroot()
            edges=[e for e in root.findall('edge') if not e.get('id','').startswith(':')]
            edge=edges[0];eid=edge.get('id')
            reverse=next(e for e in edges if e.get('from')==edge.get('to') and e.get('to')==edge.get('from'))
            edge.set('name','人民路');reverse.set('name','人民路')
            ET.ElementTree(root).write(path,encoding='utf-8',xml_declaration=True)
            connection=next(c for c in root.findall('connection') if c.get('from')==eid)
            con={'from_edge':eid,'to_edge':connection.get('to'),'from_lane':int(connection.get('fromLane')),'to_lane':int(connection.get('toLane')),'action':'delete'}
            new={'id':'new_road','from_junction':'A0','to_junction':'C2','num_lanes':1,'speed_kmh':30,'name':'新增路','geometry':'straight','bidirectional':True}
            messages={
                'set_speed':'将人民路的限速改为30公里每小时',
                'delete_edges':f'删除道路 Edge ID {eid}，只删除这个方向',
                'set_lane_count':f'把 Edge ID {eid} 的车道数改为1',
                'set_permissions':f'把 Edge ID {eid} 的通行权限改为禁止 truck',
                'set_oneway':f'将道路 [{eid},{reverse.get("id")}] 改为单向，保留方向 keep_edge_ids=["{eid}"]',
                'set_connections':'修改车道连接，connections_json='+json.dumps([con]),
                'crop':'裁剪路网，仅保留 crop_edge_ids='+json.dumps([e.get('id') for e in edges if e.get('id')!=eid]),
                'add_edge':'增加道路，new_edge_json='+json.dumps(new,ensure_ascii=False),
            }
            cases.append({'operation':operation,'session_id':sid,'owner':owner,'network_id':job['network_id'],'edge_id':eid,'message':messages[operation]})
    finally:
        await manager.close();await engine.dispose()
    (ROOT/'tests/results/live/operations_seed.json').write_text(json.dumps(cases,ensure_ascii=False,indent=2),encoding='utf-8')


def main():
    (ROOT/'tests/results/live').mkdir(parents=True,exist_ok=True)
    url,name=asyncio.run(allocate())
    identity='--query-identity' in sys.argv
    sessions_mode='--sessions' in sys.argv
    sidebar_mode='--sidebar' in sys.argv
    visual_mode='--visualization' in sys.argv
    traffic_mode='--traffic' in sys.argv
    if traffic_mode:
        from live_traffic_e2e import seed as traffic_seed
        asyncio.run(traffic_seed(url,name))
    elif visual_mode:
        from live_visualization_e2e import seed as visual_seed
        asyncio.run(visual_seed(url,name))
    elif sessions_mode:
        pass # Application lifespan creates tables; HTTP session creation is part of this test.
    elif identity:
        from live_query_identity import seed as identity_seed
        asyncio.run(identity_seed(url,name))
    else:
        asyncio.run(seed(url,name))
    os.environ['LOG_DIR']=str(ROOT/'tests/results/flow_refactor'/name/'log')
    environment=os.environ.copy();environment.update(DATABASE_URL=url,OUTPUT_ROOT=str(ROOT/'outputs/diagnostics'/name),PYTHONIOENCODING='utf-8')
    environment['UPLOAD_ROOT']=str(ROOT/'workspace/diagnostics'/name/'uploads')
    flags=subprocess.CREATE_NO_WINDOW if sys.platform=='win32' else 0
    backend=frontend=None
    with (ROOT/'tests/results/live/operations_backend.log').open('w',encoding='utf-8') as back, (ROOT/'tests/results/live/operations_vite.log').open('w',encoding='utf-8') as front:
        try:
            backend=subprocess.Popen([sys.executable,'-m','uvicorn','backend.api.app:app','--host','127.0.0.1','--port','8102'],cwd=ROOT,env=environment,stdout=back,stderr=subprocess.STDOUT,creationflags=flags)
            ready('http://127.0.0.1:8102/health',backend)
            frontend=subprocess.Popen([shutil.which('node'),str(ROOT/'frontend/node_modules/vite/bin/vite.js'),'--config',str(ROOT/'tests/vite_operations.config.mjs')],cwd=ROOT,env=environment,stdout=front,stderr=subprocess.STDOUT,creationflags=flags)
            ready('http://127.0.0.1:5176/',frontend)
            print(json.dumps({'isolated_database':name,'backend':8102,'frontend':5176}),flush=True)
            script='live_traffic_e2e.py' if traffic_mode else 'live_visualization_e2e.py' if visual_mode else 'live_sidebar_e2e.py' if sidebar_mode else 'live_sessions_e2e.py' if sessions_mode else 'live_query_identity.py' if identity else 'live_operations.py'
            return subprocess.run([sys.executable,str(ROOT/'tests'/script)],cwd=ROOT,env=environment,creationflags=flags).returncode
        finally:stop(frontend);stop(backend)

if __name__=='__main__': raise SystemExit(main())
