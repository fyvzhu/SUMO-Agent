"""Real model + Vite + MySQL + native SUMO, seven methods and uploaded input roles."""
from dialogue_view import response_text, confirmed_preview
import asyncio,hashlib,json,time
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock,patch
import httpx
from playwright.async_api import async_playwright,expect
from helpers import ROOT
from backend.skill_runtime.traffic_models import METHOD_LABELS
from test_traffic_skills import TrafficSkillTests

BASE='http://127.0.0.1:5176'
EDGE='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'

async def seed(url,name):
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from backend.persistence.models.base import Base
    from backend.domain.state import DialogueState
    from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
    from backend.simulation.jobs import NetworkJobManager
    from backend.skill_runtime.runtime import SkillRuntime
    from backend.infrastructure.sumo import real_network as rn
    from test_network_visualization_background import scene_osm
    engine=create_async_engine(url)
    async with engine.begin() as connection:await connection.run_sync(Base.metadata.create_all)
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=90)
    manager=NetworkJobManager(sessions,ROOT/'outputs/diagnostics'/name,runtime);await manager.start()
    fixture=TrafficSkillTests();await fixture.asyncSetUp();cases=[]
    try:
        for method in METHOD_LABELS:
            owner='traffic-'+method+'-'+uuid4().hex[:8];state=DialogueState(owner);sid=state.new_session().session_id
            async with sessions() as session:await DialogueStateRepository(session).save(state)
            real=method in {'geo_od','gps'}
            parameters={'network_type':'real','area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]} if real else {
                'network_type':'simplified','nx':3,'ny':3,'road_length_m':100,'lanes':1}
            with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
                job=await manager.submit_network(owner,parameters,uuid4().hex,session_id=sid);await manager._tasks[job['id']]
            source=await manager.artifact(owner,job['network_id'],'network');assert source
            data=fixture.params(method);files=data.pop('input_files',{});data.pop('source_file');data.pop('source_sha256')
            if real:
                import sumolib
                net=sumolib.net.readNet(str(source));edge=net.getEdges()[0];shape=edge.getShape()
                def point(fraction):
                    a,b=shape[0],shape[-1];return net.convertXY2LonLat(a[0]+(b[0]-a[0])*fraction,a[1]+(b[1]-a[1])*fraction)
                data['crs']='EPSG:4326'
                if method=='geo_od':
                    a,b=point(.2),point(.8)
                    files={'od_data':fixture.csv('real_geo.csv',['origin_lon','origin_lat','destination_lon','destination_lat','begin','end','vehicle_count'],[[*a,*b,0,60,4]])}
                else:
                    files={'gps':fixture.csv('real_gps.csv',['vehicle_id','timestamp','lon','lat'],[['car1',i*5,*point(f)] for i,f in enumerate((.2,.5,.8))])}
            if method=='detector':files.pop('route_pool',None)
            cases.append({'method':method,'owner':owner,'session_id':sid,'network_id':job['network_id'],
                'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'parameters':data,
                'files':{role:{'name':Path(file).name,'text':Path(file).read_text(encoding='utf-8')} for role,file in files.items()}})
    finally:fixture.doCleanups();await manager.close();await engine.dispose()
    (ROOT/'tests/results/live/traffic_live_seed.json').write_text(json.dumps(cases,ensure_ascii=False,indent=2),encoding='utf-8')

async def main():
    cases=json.loads((ROOT/'tests/results/live/traffic_live_seed.json').read_text(encoding='utf-8'))
    report={'actual_model':True,'actual_vite':True,'actual_mysql':True,'actual_sumo':True,'osm_source':'controlled OSM fixture with building','cases':[]}
    target=ROOT/'tests/results/live/traffic_live_result.json'
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    async with httpx.AsyncClient(base_url=BASE,timeout=150) as client,async_playwright() as playwright:
        browser=await playwright.chromium.launch(executable_path=EDGE,headless=True)
        try:
            for case in cases:
                owner,sid=case['owner'],case['session_id'];identity={'user_id':owner,'session_id':sid};row={'method':case['method'],'steps':[]};report['cases'].append(row)
                async def chat(text=None,obj=None):
                    response=await client.post('/api/chat',json={**identity,'message_id':uuid4().hex,**({'text':text} if text else {'attachments':[{'resource_id':obj['id'],'type':obj['type']}]})})
                    response.raise_for_status();value=response.json();row['steps'].append(value);save();return value
                async def wait_job(response):
                    job=next(m['object'] for m in response['messages'] if (m.get('object') or {}).get('type')=='job')
                    start=time.monotonic()
                    while True:
                        answer=await client.get('/api/jobs/'+job['id'],params=identity);answer.raise_for_status();current=answer.json()
                        if current['status'] not in {'PENDING','RUNNING'}:break
                        assert time.monotonic()-start<150;await asyncio.sleep(.4)
                    assert current['status']=='SUCCESS',current.get('error')
                    artifact=await client.get('/api/networks/'+current['network_id']+'/artifacts/routes',params=identity)
                    artifact.raise_for_status();assert b'<vehicle' in artifact.content
                    return current
                await chat(obj={'type':'network','id':case['network_id']})
                method=case['method'];params=case['parameters'];inputs={}
                if method=='random':
                    response=await chat('我想生成随机车流，默认目录')
                    assert response['messages'][-1]['interaction']['kind']=='choice',response
                    response=await chat('中')
                    assert '3600' in response_text(response) and '泊松' in response_text(response),response
                elif method=='od_pair':
                    response=await chat('我想按指定起终点生成车流')
                    assert not any((m.get('object') or {}).get('type')=='job' for m in response['messages'])
                    response=await chat(f"起点 Edge ID {params['origin']}，终点 Edge ID {params['destination']}，总共5辆，生成时段0到60秒，默认目录。")
                else:
                    refs=[]
                    for item in case['files'].values():
                        upload=await client.post('/api/uploads',data=identity,
                            files={'file':(item['name'],item['text'].encode('utf-8'),'application/octet-stream')})
                        upload.raise_for_status()
                        refs.append(dict(type='file',resource_id=upload.json()['resource_id']))
                    result=await client.post('/api/chat',json={**identity,'message_id':uuid4().hex,
                        'text':'我想使用'+METHOD_LABELS[method]+'生成车流，生成时段0到60秒，默认目录。','attachments':refs})
                    result.raise_for_status()
                    response=result.json()
                    row['steps'].append(response)
                    save()
                    listing=await client.get('/api/traffic-inputs',params=identity)
                    for record in listing.json()['inputs']:inputs[record['role']]=record['id']
                assert confirmed_preview(response),response
                first=await wait_job(await chat('确认'));row['clarified_job']=first['status'];save()
                # Same conversation/source, explicit known fields and registered resources.
                complete={k:v for k,v in params.items() if k not in {'crs'} or method in {'geo_od','gps'}}
                complete['inputs']=inputs
                if method=='detector':complete['inputs']={**inputs,'route_pool':first['network_id']}
                if method=='random':complete={'method':'random','traffic_level':'heavy','begin':0,'end':60}
                complete['network_id']=case['network_id']
                second_response=await chat('使用默认目录，请按这些完整参数生成车流：'+json.dumps(complete,ensure_ascii=False))
                assert confirmed_preview(second_response),second_response
                second=await wait_job(await chat('确认'));row['complete_job']=second['status'];save()
                networks=(await client.get('/api/networks',params=identity)).json()['networks'];assert len(networks)==1
                traffic=(await client.get('/api/traffic',params=identity)).json()['traffic'];assert len(traffic)==2
                source=(await client.post('/api/networks/'+case['network_id']+'/visualization',params=identity,json={})).json()
                assert source['source_sha256']==case['source_sha256']
                foreign=(await client.get('/api/traffic',params={'user_id':owner,'session_id':'other'})).json()['traffic'];assert not foreign
                page=await browser.new_page(viewport={'width':1440,'height':950});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                await page.goto(BASE);await expect(page.locator('#message-input')).to_be_enabled(timeout=20000)
                await page.locator('#user-id').fill(owner);await page.locator('#user-id').press('Enter')
                await expect(page.get_by_role('log')).to_contain_text('车流',timeout=20000)
                await page.locator('#tab-demand').click()
                filename=traffic[0]['filename'];await expect(page.locator('.sidebar')).to_contain_text(filename,timeout=20000)
                card=page.locator('.sidebar-card').filter(has_text=filename)
                await card.locator('summary').click()
                async with page.expect_download() as download:
                    await card.get_by_role('button',name='车流路线 .rou.xml',exact=False).click()
                item=await download.value;await item.save_as(str(ROOT/f'tests/results/live/traffic_{method}_download.rou.xml'))
                await page.screenshot(path=str(ROOT/f'tests/results/live/traffic_{method}_resources.png'),full_page=True)
                assert not errors,errors;row.update(passed=True,browser_errors=errors,filename=filename,download=True);save();await page.close()
                print(json.dumps({'method':method,'clarified':'SUCCESS','complete':'SUCCESS','browser':'passed'}),flush=True)
        finally:await browser.close()
    report['passed']=True;save();print(json.dumps({'passed':True,'methods':len(report['cases'])}),flush=True)

if __name__=='__main__':
    try:asyncio.run(main())
    except BaseException:
        import traceback
        (ROOT/'tests/results/live/traffic_live_error.txt').write_text(traceback.format_exc(),encoding='utf-8')
        raise
