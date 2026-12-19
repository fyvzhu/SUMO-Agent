"""Offline replay of saved OSM downloads with real od2trips, duarouter and SUMO."""
from pathlib import Path
from collections import Counter
import asyncio, csv, hashlib, json, os, shutil, subprocess, sys, tempfile
from xml.etree import ElementTree as ET
from unittest.mock import AsyncMock, patch

BASE = Path(__file__).resolve().parent / 'results'
sys.path.insert(0, str(BASE.parents[1]))
os.environ['LOG_DIR'] = str(BASE / 'verify_zones')
from backend.infrastructure.sumo.admin_zones import prepare_zones
from backend.infrastructure.sumo.environment import find_binary
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
from backend.uploads.parsing import parse_upload


async def verify(name, directory, replay=False):
    runtime = SkillRuntime(BASE.parents[1]/'backend/sumo_skills')
    osm = sorted(BASE.glob('place_live_*/'+name+'/*.osm.xml'))[-1]
    source = next(osm.parent.glob('*.net.xml'))
    meta = json.loads((osm.parent/'manifest.json').read_text(encoding='utf8'))
    for other in sorted(BASE.glob('place_live_*/'+name+'/manifest.json')):
        loc = json.loads(other.read_text(encoding='utf8'))
        if not meta.get('geocoding') and loc.get('bbox') == meta.get('bbox'):
            meta['geocoding'] = loc.get('geocoding')
    if replay:
        from backend.infrastructure.sumo.real_network import OSM_MAP_ENDPOINT
        with patch('backend.infrastructure.sumo.real_network._download_osm', AsyncMock(return_value=(osm.read_bytes(), OSM_MAP_ENDPOINT))):
            result = await runtime.invoke('real-network-generation-skill', dict(area_mode='bbox',bbox=meta['bbox']),directory)
        net = result.artifacts['network']
        assert result.metadata['validated'] and 'poly' in result.artifacts
        assert json.loads(result.artifacts['metadata'].read_text(encoding='utf8'))['admin_zones']==result.metadata['admin_zones']
    else:
        net = directory/source.name
        shutil.copyfile(source, net)
        result = await prepare_zones(SkillResult(dict(network=net,osm=osm),meta),runtime)
    report = result.metadata['admin_zones']
    print(name,report,flush=True)
    if name=='tiananmen':
        assert report['status']=='unavailable' and 'taz' not in result.artifacts
        return
    assert report['status']=='ready'
    zones = ET.parse(result.artifacts['taz']).findall('taz')
    with result.artifacts['zone_ids'].open(encoding='utf-8-sig') as f:
        ids=[r['zone_id'] for r in csv.DictReader(f)]
    assert ids==[z.get('id') for z in zones]
    mapping={e.get('id'):z.get('id') for z in zones for e in z}
    pairs=Counter({(a,b):5 for a,b in zip(ids,ids[1:]+ids[:1])})
    matrix=directory/'od.csv'
    with matrix.open('w',encoding='utf8',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['origin_zone','destination_zone','begin','end','vehicle_count'])
        for (a,b),count in pairs.items():
            writer.writerow([a,b,0,600,count])
    for kind in ['taz','zones_geojson','zones_shp']:
        path=result.artifacts[kind]
        if kind!='taz':
            assert parse_upload(path.read_bytes(),path.suffix)['feature_count']==len(ids)
            if name!='university':continue
        params=dict(method='taz_od',source_file=str(net),source_sha256=hashlib.sha256(net.read_bytes()).hexdigest(),
                    input_files={'zones':str(path),'od_matrix':str(matrix)},begin=0,end=600,seed=42)
        run=directory/kind
        demand=await runtime.invoke(TRAFFIC_SKILLS['taz_od'],params,run)
        routes=demand.artifacts['routes']
        paths=[v.find('route').get('edges').split() for v in ET.parse(routes).findall('vehicle')]
        assert Counter((mapping[p[0]],mapping[p[-1]]) for p in paths)==pairs
        trips=run/'arrivals.xml'
        subprocess.run([find_binary('sumo',runtime.sumo_home),'-n',net,'-r',routes,'--end','7200',
                        '--tripinfo-output',trips,'--time-to-teleport','-1','--no-step-log','true',
                        '--seed','42'],check=True,timeout=180,capture_output=True)
        arrived=len(ET.parse(trips).findall('tripinfo'))
        print(name,kind,sum(pairs.values()),len(paths),arrived,flush=True)
        assert arrived==sum(pairs.values())


if __name__=='__main__':
    for name in [s for s in sys.argv[1:] if not s.startswith('--')] or ['university','tiananmen','chancheng','tianhe','baoan']:
        with tempfile.TemporaryDirectory(dir=BASE) as temp:
            asyncio.run(verify(name,Path(temp),'--replay' in sys.argv))
