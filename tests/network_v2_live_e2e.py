"""Opt-in real-model/Vite/MySQL/SUMO checks. Creates isolated diagnostic users."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
BASE=os.environ.get('SUMO_TEST_BASE_URL','http://127.0.0.1:5173')
REPORT=ROOT/'tests/results/live/network_v2_live_result.json'
FINAL_DOWNLOAD='--final-download' in sys.argv
CUSTOM_GRID='--custom-grid' in sys.argv
ALL_MODES_DOWNLOAD='--all-modes-download' in sys.argv
CITY_EXTENT='--city-extent' in sys.argv
PLACES_DOWNLOAD='--places-download' in sys.argv
PLACE_FILTER=(sys.argv[sys.argv.index('--place-filter')+1] if '--place-filter' in sys.argv else None)
if FINAL_DOWNLOAD:
    REPORT=ROOT/'tests/results/live/network_v2_live_download_final.json'
if CUSTOM_GRID:
    REPORT=ROOT/'tests/results/live/network_v2_live_custom_grid.json'
if ALL_MODES_DOWNLOAD:
    REPORT=ROOT/'tests/results/live/network_v2_live_all_modes_download.json'
if CITY_EXTENT:
    REPORT=ROOT/'tests/results/live/network_v2_live_city_extent.json'
if PLACES_DOWNLOAD:
    REPORT=ROOT/'tests/results/live/network_v2_live_places_download.json'
    if PLACE_FILTER:
        REPORT=ROOT/('tests/results/live/network_v2_live_place_'+PLACE_FILTER+'.json')
if os.environ.get('SUMO_TEST_REPORT'):
    REPORT=Path(os.environ['SUMO_TEST_REPORT'])


def texts(response): return '\n'.join(m.get('text') or '' for m in response['messages'])


async def main():
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    report={'base':BASE,'cases':[],'actual_model':True,'actual_mysql':True,'osm_mocked':False}
    async with httpx.AsyncClient(base_url=BASE,timeout=150) as client:
        sessions={}
        async def chat(owner,text,mid=None):
            response=await client.post('/api/chat',json={**sessions.get(owner,{'user_id':owner}),'message_id':mid or uuid4().hex,'text':text})
            response.raise_for_status()
            reply=response.json()
            sessions[owner]=dict(user_id=owner,session_id=reply['session_id'])
            return reply
        async def get(path,owner):
            response=await client.get(path,params=sessions[owner])
            response.raise_for_status()
            return response.json()
        async def case(name,text,submit=False,upload=None,mode=None):
            owner='network-v2-'+name+'-'+uuid4().hex[:10]
            record={'name':name,'user_id':owner}
            begun=time.monotonic()
            report['cases'].append(record)
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            try:
                reply=await chat(owner,text)
                record['input']=text
                record['initial_reply']=reply
                if upload is not None:
                    if '请选择路网类型' in texts(reply): reply=await chat(owner,'1')
                    if '请选择真实路网获取方式' in texts(reply): reply=await chat(owner,str(mode))
                    control=reply['messages'][-1].get('upload')
                    assert control and control['role']=={4:'polygon',5:'od_extent',6:'taz_extent'}[mode],texts(reply)
                    filename,raw=upload
                    mid=uuid4().hex
                    response=await client.post('/api/uploads',data={**sessions[owner],'task_id':control['task_id'],'message_id':mid},files={'file':(filename,raw)})
                    response.raise_for_status()
                    reply=response.json()
                    repeated=await client.post('/api/uploads',data={**sessions[owner],'task_id':control['task_id'],'message_id':mid},files={'file':(filename,raw)})
                    assert repeated.json()==reply
                    record['upload_replay_identical']=True
                record['summary']=texts(reply)
                assert '请确认路网生成参数' in texts(reply),texts(reply)
                assert (await get('/api/jobs',owner))['jobs']==[]
                record['no_job_before_confirmation']=True
                if submit:
                    mid=uuid4().hex
                    confirmed=await chat(owner,'确认',mid)
                    again=await chat(owner,'确认',mid)
                    assert confirmed==again
                    card=next(m['object'] for m in confirmed['messages'] if m.get('object') and m['object']['type']=='job')
                    start=time.monotonic()
                    stages=[]
                    while True:
                        job=await get('/api/jobs/'+card['id'],owner)
                        phase=(job['status'],job['progress'])
                        if not stages or stages[-1]!=phase:
                            stages.append(phase); print(json.dumps({'case':name,'phase':phase},ensure_ascii=True),flush=True)
                        if job['status'] not in {'PENDING','RUNNING'}: break
                        assert time.monotonic()-start<300
                        await asyncio.sleep(1)
                    record.update(job=job,stages=stages)
                    record['generation_seconds']=round(time.monotonic()-start,3)
                    record['no_success_resource_on_failure'] = job['status']=='SUCCESS' or (await get('/api/networks',owner))['networks']==[]
                    assert job['status']=='SUCCESS',job.get('error')
                    network=await get('/api/networks/'+job['network_id'],owner)
                    record['resource']=network
                    assert network['metadata']['quality_status'] in {'pass','advisory','review_required'}
                    downloads={}
                    for kind in network['artifacts']:
                        downloaded=await client.get(f"/api/networks/{job['network_id']}/artifacts/{kind}",params=sessions[owner])
                        downloaded.raise_for_status()
                        assert downloaded.content
                        downloads[kind]={'bytes':len(downloaded.content),'content_type':downloaded.headers.get('content-type')}
                    record['downloads']=downloads
                    assert len((await get('/api/jobs',owner))['jobs'])==1
                else:
                    await chat(owner,'取消')
                    assert (await get('/api/jobs',owner))['jobs']==[]
                record['passed']=True
            except Exception as exc:
                record.update(passed=False,error_type=type(exc).__name__,error=str(exc)[:1600])
            record['elapsed_seconds']=round(time.monotonic()-begun,3)
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'case':name,'passed':record['passed'],'user_id':owner},ensure_ascii=True),flush=True)
        if PLACES_DOWNLOAD:
            for name,place in [('foshan-chancheng','佛山禅城区'),('guangzhou','广州市'),
                               ('shenzhen','深圳市'),('guangzhou-university-town','广州大学城')]:
                if PLACE_FILTER and name != PLACE_FILTER:
                    continue
                await case(name,f'我要下载{place}的真实路网，按地名范围生成。',submit=True)
            report['passed']=bool(report['cases']) and all(c['passed'] for c in report['cases'])
            report['scope']='four complete named-place download jobs, unchanged area extents, no mock HTTP/model'
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            return not report['passed']
        if CITY_EXTENT:
            await case('beijing-city-extent','生成真实路网，按地名范围生成，地名：北京市。')
            report['passed']=bool(report['cases']) and all(c['passed'] for c in report['cases'])
            report['scope']='actual city resolution and confirmation; no whole-city download submitted'
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            return not report['passed']
        if CUSTOM_GRID:
            chosen=ROOT/'tests/results/live'/('custom-grid-'+uuid4().hex[:8])
            chosen.mkdir(parents=True)
            sentinel=chosen/'manifest.json'
            sentinel.write_text('{"existing":"preserve"}',encoding='utf-8')
            await case('custom-grid',f'生成一个3×4的简化路网，道路长度200米，每方向2车道，输出目录指定为 {chosen}，请直接存放在这个目录中。',submit=True)
            record=report['cases'][-1]
            record['existing_manifest_preserved']=sentinel.read_text()=='{"existing":"preserve"}'
            record['direct_custom_directory']=not list(chosen.glob('manifest_*.json')) and len(list(chosen.glob('simplified_network_*.net.xml')))==1
            report['passed']=record['passed'] and record['existing_manifest_preserved'] and record['direct_custom_directory']
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'passed':report['passed'],'cases':1}),flush=True)
            return not report['passed']
        await case('grid','生成一个3×4的简化路网，道路长度200米，每方向2车道。',submit=True)
        await case('bbox','下载真实路网，bbox=[116.393,39.905,116.399,39.910]',submit=True)
        if FINAL_DOWNLOAD:
            report['passed']=bool(report['cases']) and all(c['passed'] for c in report['cases'])
            REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'passed':report['passed'],'cases':len(report['cases'])}),flush=True)
            return not report['passed']
        await case('coordinates','生成真实路网，中心经度116.397，纬度39.908，半径0.3公里。',submit=ALL_MODES_DOWNLOAD)
        await case('place','按地名范围生成真实路网，地名：北京天安门广场。' if ALL_MODES_DOWNLOAD else
                   '按地名范围生成真实路网，地名：中国北京市东城区。',submit=ALL_MODES_DOWNLOAD)
        geometry={'type':'Polygon','coordinates':[[[116.393,39.905],[116.399,39.905],[116.399,39.910],[116.393,39.910],[116.393,39.905]]]}
        polygon=json.dumps({'type':'Feature','properties':{},'geometry':geometry}).encode()
        zones=json.dumps({'type':'FeatureCollection','features':[{'type':'Feature','properties':{'id':'TAZ1'},'geometry':geometry}]}).encode()
        od=b'O_lon,O_lat,D_lon,D_lat\n116.394,39.906,116.398,39.909\n'
        await case('polygon','我要生成真实路网。',upload=('boundary.geojson',polygon),mode=4,submit=ALL_MODES_DOWNLOAD)
        await case('od','我要生成真实路网。',upload=('od.csv',od),mode=5,submit=ALL_MODES_DOWNLOAD)
        await case('taz','我要生成真实路网。',upload=('zones.geojson',zones),mode=6,submit=ALL_MODES_DOWNLOAD)
    report['passed']=bool(report['cases']) and all(c['passed'] for c in report['cases'])
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':report['passed'],'cases':len(report['cases'])}),flush=True)
    return not report['passed']


if __name__=='__main__': raise SystemExit(asyncio.run(main()))
