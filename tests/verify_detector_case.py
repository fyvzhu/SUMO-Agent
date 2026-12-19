"""Replay supplied samples, preserving all inputs and the original output directory."""
import asyncio, csv, hashlib, os, subprocess, sys, tempfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ['LOG_DIR']=str(ROOT/'tests/results/detector-check')
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
from backend.infrastructure.sumo.traffic_common import load_sumo_lib,demand_boundaries

folder=ROOT/r"outputs\U0001__acdaa52ab049\session_008_20261217_112730_385287\output_20261217_113319_293298"
network=folder/'real_network_20261217_113319_293298.net.xml'
data=ROOT/'手动测试/车流生成'
counts=data/'6、道路检测器流量/counts.csv'
pool=counts.parent/'detector_route_pool.rou.xml'
gps=data/'7、GPS 车辆轨迹/gps.csv'
runtime=SkillRuntime(ROOT/'backend/sumo_skills')
def rows(path):
    with path.open(encoding='utf-8-sig') as f:return list(csv.DictReader(f))

def check_routes(path,ids):
    routes=[r.get('edges').split() for r in ET.parse(path).iter('route')]
    net=load_sumo_lib(runtime).net.readNet(str(network))
    entries,exits=demand_boundaries(net,'passenger')
    valid=[r for r in routes if len(r)>1 and r[0] in entries and r[-1] in exits]
    for label,rs in [('all',routes),('boundary',valid)]:
        print(path.name,label,len(rs),'missing',sorted(ids-{e for r in rs for e in r}),flush=True)

async def verify(mode,output):
    method='gps' if mode=='gps' else 'detector'
    files={'counts':str(counts)} if method=='detector' else {'gps':str(gps)}
    if mode=='manual':files['route_pool']=str(pool)
    digest=hashlib.sha256(network.read_bytes()).hexdigest()
    args=dict(method=method,source_file=str(network),source_sha256=digest,input_files=files,seed=42,begin=0,end=3600)
    result=await runtime.invoke(TRAFFIC_SKILLS[method],args,output)
    vehicles=ET.parse(result.artifacts['routes']).findall('vehicle')
    print(mode,'vehicles',len(vehicles),flush=True)
    from backend.infrastructure.sumo.environment import find_binary
    arrivals=output/'arrivals.xml'
    sim=subprocess.run([find_binary('sumo',runtime.sumo_home),'-n',network,'-r',result.artifacts['routes'],
                        '--end','7200','--tripinfo-output',arrivals,'--no-step-log','true',
                        '--duration-log.statistics','true'],
                        capture_output=True,timeout=240,check=True)
    arrived=len(ET.parse(arrivals).findall('tripinfo'))
    print(sim.stdout.decode(errors='replace')[-1150:],sim.stderr.decode(errors='replace')[:550],flush=True)
    print(mode,'arrived by 7200s',arrived,'of',len(vehicles),flush=True)
    assert arrived>0
    if mode=='gps':
        assert len(vehicles)==len({r['vehicle_id'] for r in rows(gps)})
        return
    target={(r['edge_id'],float(r['begin']),float(r['end'])):int(r['count']) for r in rows(counts)}
    sampled=ET.parse(output/'sampled.rou.xml').findall('vehicle')
    def signature(items):
        return {v.get('id'): v.find('route').get('edges') for v in items}
    assert signature(sampled)==signature(vehicles), 'routing altered detector paths'
    actual=Counter()
    for v in vehicles:
        depart=float(v.get('depart'))
        edges=v.find('route').get('edges').split()
        for key in target:
            edge,b,e=key
            if b<=depart<e:actual[key]+=edges.count(edge)
    print('observed',len(target),'positive coverage',sum(actual[k]>0 for k in target),
          'exact',sum(actual[k]==val for k,val in target.items()),'abs error',sum(abs(actual[k]-val) for k,val in target.items()),flush=True)
    print('differences',[(k,n,actual[k]) for k,n in target.items() if n!=actual[k]][:10],flush=True)
    if mode=='auto':assert actual==Counter(target)
    assert all(actual[k] for k,n in target.items() if n>0)

if __name__=='__main__':
    (ROOT/'tests/results').mkdir(exist_ok=True)
    for mode in sys.argv[1:] or ['auto','manual','gps']:
        if mode=='audit':
            for path in [folder/'candidate.rou.xml',pool]:
                check_routes(path,{r['edge_id'] for r in rows(counts)})
        else:
            with tempfile.TemporaryDirectory(dir=ROOT/'tests/results') as d:
                asyncio.run(verify(mode,Path(d)/'output'))
