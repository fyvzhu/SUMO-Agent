"""Actual model -> Vite -> API -> Flow -> MySQL job -> registered Skill -> SUMO."""
from dialogue_view import response_text, confirmed_preview
import asyncio
import json
from pathlib import Path
import time
from uuid import uuid4
import httpx

ROOT=Path(__file__).resolve().parents[1]

async def main():
    seed=json.loads((ROOT/'tests/results/live/operations_seed.json').read_text(encoding='utf-8'))
    report={'actual_model':True,'actual_vite':True,'actual_mysql':True,'actual_sumo':True,
        'source':'actual netgenerate grid with deterministic Chinese names; not a live OSM download','cases':[]}
    target=ROOT/'tests/results/live/operations_live_result.json'
    async with httpx.AsyncClient(base_url='http://127.0.0.1:5176',timeout=150) as client:
        async def chat(owner,text,mid=None):
            response=await client.post('/api/chat',json={'user_id':owner,'session_id':case['session_id'],'message_id':mid or uuid4().hex,'text':text})
            response.raise_for_status();return response.json()
        async def get(owner,path):
            response=await client.get(path,params={'user_id':owner,'session_id':case['session_id']});response.raise_for_status();return response.json()
        for case in seed:
            owner=case['owner'];row={'operation':case['operation'],'owner':owner};report['cases'].append(row)
            try:
                source=case['network_id'];eid=case['edge_id']
                focused=await client.post('/api/chat',json={'user_id':owner,'session_id':case['session_id'],'message_id':uuid4().hex,'object':{'type':'network','id':source}})
                focused.raise_for_status()
                query=await chat(owner,'查询人民路的道路详情，包括限速和车道数')
                row['query']=query
                assert eid in str(query),'Query did not find Chinese named road'
                message=case['message']+'，默认目录'
                preview=await chat(owner,message);row['preview']=preview
                text=response_text(preview)
                assert confirmed_preview(preview),text
                jobs=await get(owner,'/api/jobs');assert len(jobs['jobs'])==1,'Submitted before confirmation'
                mid=uuid4().hex
                confirmed=await chat(owner,'确认',mid);row['confirmed']=confirmed
                replay=await chat(owner,'确认',mid);assert confirmed==replay
                obj=next(m['object'] for m in confirmed['messages'] if m.get('object'))
                started=time.monotonic()
                while True:
                    job=await get(owner,'/api/jobs/'+obj['id'])
                    if job['status'] not in {'PENDING','RUNNING'}:break
                    assert time.monotonic()-started<120
                    await asyncio.sleep(.5)
                row['job']=job
                assert job['status']=='SUCCESS',job.get('error')
                networks=await get(owner,'/api/networks');assert len(networks['networks'])==2
                for nid in (source,job['network_id']):
                    download=await client.get(f'/api/networks/{nid}/artifacts/network',params={'user_id':owner,'session_id':case['session_id']})
                    assert download.status_code==200 and b'<net' in download.content
                row['passed']=True
                print(json.dumps({'operation':case['operation'],'passed':True}),flush=True)
            except Exception as exc:
                row.update(passed=False,error=str(exc))
                print(json.dumps({'operation':case['operation'],'passed':False,'error':str(exc)},ensure_ascii=True),flush=True)
            target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return all(c.get('passed') for c in report['cases'])

if __name__=='__main__': raise SystemExit(not asyncio.run(main()))
