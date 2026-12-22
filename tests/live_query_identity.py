"""Actual model/Vite/API regressions for both owned network kinds and filenames."""
from dialogue_view import response_text, confirmed_preview
import asyncio,json,sys,time
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch,AsyncMock
import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


async def seed(url,name):
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from backend.persistence.models.base import Base
    from backend.skill_runtime.runtime import SkillRuntime
    from backend.simulation.jobs import NetworkJobManager
    from backend.infrastructure.sumo import real_network as rn
    from backend.domain.state import DialogueState
    from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
    engine=create_async_engine(url)
    async with engine.begin() as connection:await connection.run_sync(Base.metadata.create_all)
    manager=NetworkJobManager(async_sessionmaker(engine,expire_on_commit=False),ROOT/'outputs/diagnostics'/name,
        SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=90))
    owner='query-identity-'+uuid4().hex[:10]
    state = DialogueState(owner)
    sid = state.new_session().session_id
    async with manager.session_factory() as session:
        await DialogueStateRepository(session).save(state)
    records=[]
    await manager.start()
    try:
        actual_osms=sorted((ROOT/'outputs/diagnostics').glob('live-names-*/*.osm.xml'))
        assert actual_osms,'Existing actual OSM snapshot is required; not silently replaced with synthetic data'
        for kind in ('simplified','real'):
            parameters=({'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':2}
                if kind=='simplified' else {'network_type':'real','area_mode':'bbox','bbox':[116.3896,39.8988,116.3933,39.9058]})
            with patch.object(rn,'_download_osm',AsyncMock(return_value=(actual_osms[-1].read_bytes(),rn.OSM_MAP_ENDPOINT))):
                job=await manager.submit_network(owner,parameters,uuid4().hex, session_id=sid)
                await manager._tasks[job['id']]
            record=await manager.get_network(owner,job['network_id'])
            assert record,'Source job failed'
            catalog=await manager.source_catalog(owner,record['id'])
            edge_id=next(iter(catalog.edges))
            records.append({'kind':kind,'id':record['id'],'filename':record['filename'],'edge_id':edge_id,
                'lane_id':catalog.edges[edge_id].find('lane').get('id')})
    finally:await manager.close();await engine.dispose()
    (ROOT/'tests/results/live/query_identity_seed.json').write_text(json.dumps({'owner':owner,'session_id':sid,'records':records},indent=2),encoding='utf-8')


async def main():
    data=json.loads((ROOT/'tests/results/live/query_identity_seed.json').read_text(encoding='utf-8'))
    owner=data['owner'];grid,real=data['records']
    report={'actual_model':True,'actual_vite':True,'actual_mysql':True,'actual_sumo':True,
        'real_source':'cached actual OpenStreetMap snapshot, reconverted and validated; no new download claim','steps':[]}
    target=ROOT/'tests/results/live/query_identity_live_result.json'
    async with httpx.AsyncClient(base_url='http://127.0.0.1:5176',timeout=150) as client:
        async def chat(text=None,obj=None,mid=None):
            body={'user_id':owner,'session_id':data['session_id'],'message_id':mid or uuid4().hex,**({'text':text} if text else {'attachments':[{'resource_id':obj['id'],'type':obj['type']}]})}
            response=await client.post('/api/chat',json=body);response.raise_for_status()
            result=response.json();report['steps'].append({'request':body,'response':result})
            target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return result
        await chat('我想下载路网')
        result=await chat(f"我想查询{grid['filename']}的 Edge ID {grid['edge_id']} 的限速情况")
        assert grid['edge_id'] in response_text(result) and 'speed_kmh' in response_text(result),response_text(result)
        report['full_filename_query_without_resource_click']=True
        await chat(obj={'type':'network','id':grid['id']})
        result=await chat('我希望查询该路网A0_3的限速情况')
        assert 'A0_3' in response_text(result) and ('不存在' in response_text(result) or '0 条' in response_text(result)),response_text(result)
        assert '严格布尔值' not in response_text(result)
        report['unknown_id_explained']=True
        await chat(obj={'type':'network','id':grid['id']})
        result=await chat(f"查询 Edge ID {grid['edge_id']} 的限速")
        assert 'speed_kmh' in response_text(result),response_text(result)
        report['click_then_query']=True
        for record in (grid,real):
            result=await chat(f"查询 {record['filename']} 中 Edge ID {record['edge_id']} 的限速")
            assert record['edge_id'] in response_text(result) and 'speed_kmh' in response_text(result),response_text(result)
            original=await client.get(f"/api/networks/{record['id']}/artifacts/network",params={'user_id':owner})
            result=await chat(f"将 {record['filename']} 的 Edge ID {record['edge_id']} 限速修改为27公里每小时，默认目录")
            assert confirmed_preview(result),response_text(result)
            mid=uuid4().hex;confirmed=await chat('确认',mid=mid)
            replay=await chat('确认',mid=mid);assert confirmed==replay
            obj=next(m['object'] for m in confirmed['messages'] if m.get('object'))
            start=time.monotonic()
            while True:
                response=await client.get('/api/jobs/'+obj['id'],params={'user_id':owner});response.raise_for_status();job=response.json()
                if job['status'] not in {'PENDING','RUNNING'}:break
                assert time.monotonic()-start<120
                await asyncio.sleep(.5)
            assert job['status']=='SUCCESS',job.get('error')
            query=await client.post(f"/api/networks/{job['network_id']}/query",params={'user_id':owner},json={'operation':'road_details','edge_ids':[record['edge_id']]})
            query.raise_for_status();assert abs(query.json()['matches'][0]['speed_kmh']-27)<.03
            previous=await client.get(f"/api/networks/{record['id']}/artifacts/network",params={'user_id':owner})
            assert original.content==previous.content
            report[record['kind']+'_query_edit']=True
        response=await client.get('/api/networks',params={'user_id':owner});response.raise_for_status()
        assert all(n['filename']==n['name'] and n['filename'].endswith('.net.xml') for n in response.json()['networks'])
        report['sidebar_names_match_files']=True
    report['passed']=True;target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='steps'}),flush=True)

if __name__=='__main__':asyncio.run(main())
