"""Read-only live geocoder/provider diagnosis; never touches business MySQL."""
import asyncio, json, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import httpx
from backend.config.config import settings
from backend.infrastructure.sumo.real_network import NOMINATIM, OSM_MAP_ENDPOINT, OVERPASS_ENDPOINTS

async def main():
    directory=ROOT/'tests/results/place_repair';directory.mkdir(parents=True,exist_ok=True)
    records={}
    async with httpx.AsyncClient(timeout=35,headers={'User-Agent':settings.osm_user_agent}) as client:
        for place in ['广州大学城','北京天安门','佛山禅城区','深圳宝安区','广州天河区']:
            try:
                response=await client.get(NOMINATIM,params={'q':place,'format':'jsonv2','limit':5,'dedupe':1})
                response.raise_for_status();records[place]=response.json()
                print(json.dumps({place:records[place]},ensure_ascii=True),flush=True)
            except Exception as exc:records[place]={'error':str(exc)};print(place,type(exc).__name__,str(exc),flush=True)
            await asyncio.sleep(1.1)
        (directory/'geocoding.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
        query='[out:xml][timeout:25];way["highway"](23.0334069,113.3683159,23.0734069,113.4083159);(._;>;);out body;'
        requests = [('GET', OSM_MAP_ENDPOINT, {'params': {'bbox':'113.3683159,23.0334069,113.4083159,23.0734069'}})]
        requests.extend(('POST', endpoint, {'data': {'data':query}}) for endpoint in OVERPASS_ENDPOINTS)
        for method,url,kwargs in requests:
            start=time.monotonic()
            try:
                r=await client.request(method,url,**kwargs)
                print(method,url,r.status_code,len(r.content),round(time.monotonic()-start,2),r.text[:240] if r.is_error or 'html' in r.text[:100] else '',flush=True)
                if r.status_code==200 and '<osm' in r.text[:200]:(directory/('probe_'+method+'_'+httpx.URL(url).host+'.osm.xml')).write_bytes(r.content)
            except Exception as exc:print(method,url,type(exc).__name__,str(exc),round(time.monotonic()-start,2),flush=True)

if __name__=='__main__':asyncio.run(main())
