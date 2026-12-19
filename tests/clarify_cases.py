"""Isolated skill evaluation fixtures. No database or application server."""
import asyncio, json, os, sys, shutil, subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
run_name = os.environ.get('DIALOGUE_EVAL_RUN','dialogue_eval')
if not run_name.isidentifier():
    raise ValueError('Choose a single test run identifier')
RUN = ROOT/'tests/results'/run_name
DATA = RUN/'测试 inputs'
DATA.mkdir(parents=True, exist_ok=True)
os.environ.update(LOG_DIR=str(RUN/'log'), LOCAL_INPUT_ROOTS=str(DATA),
                  TRAFFIC_CACHE_ROOT=str(RUN/'cache'))
from backend.skill_runtime.registry import default_registry
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS, ROLE_LABELS, REQUIRED_ROLES
SKILLS = ROOT/'backend/sumo_skills'
REG = default_registry()
NQ,NE,V,TQ,TE,S,R = [x+'-skill' for x in ('network-query','network-edit','network-visualization','traffic-query','traffic-edit','simplified-network-generation','real-network-generation')]
def save(path, obj):
    tmp = path.with_suffix('.part')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf8')
    tmp.replace(path)
def load(path):
    return json.loads(path.read_text(encoding='utf8'))

async def fixtures():
    from test_network_edit import NetworkEditTests
    from test_traffic_skills import TrafficSkillTests
    from test_demand_domain import DemandDomainTests
    from backend.infrastructure.sumo.environment import find_binary
    n,t,d = NetworkEditTests(),TrafficSkillTests(),DemandDomainTests()
    try:
        for obj in (n,t,d):
            await obj.asyncSetUp()
        for source,name in [(n.source,'街区.net.xml'),(d.net,'双路.net.xml'),(d.source,'早高峰.rou.xml'),(t.source,'网格.net.xml')]:
            shutil.copyfile(source,DATA/name)
        for method in ('geo_od','taz_od','turn_ratio','detector','gps'):
            for value in t.params(method)['input_files'].values():
                shutil.copy(value,DATA)
        shutil.copy(SKILLS/TRAFFIC_SKILLS['od_pair']/'assets/edge_od.csv',DATA)
        conn = next(e for e in ET.parse(n.source).findall('connection') if e.get('from')=='east' and e.get('to')!='east_reverse')
        info = [t.a,t.b,t.route[1].getID(),conn.get('to'),int(conn.get('fromLane')),int(conn.get('toLane'))]
        print(info)
        save(RUN/'fixture.json',info)
        (DATA/'位置.csv').write_text(f'detector_id,edge_id,lane_id,pos_m\nD1,{t.a},{t.a}_0,10\n')
        (DATA/'计数.csv').write_text('detector_id,begin,end,count\nD1,0,60,5\n')
        (DATA/'范围.csv').write_text('O_lon,O_lat,D_lon,D_lat\n116.399,39.899,116.402,39.902\n')
        save(DATA/'边界.geojson',{'type':'FeatureCollection','features':[{'type':'Feature','properties':{'id':'A'},'geometry':{'type':'Polygon','coordinates':[[[116.399,39.899],[116.402,39.899],[116.402,39.902],[116.399,39.902],[116.399,39.899]]]}}]})
        (DATA/'nodes.xml').write_text('<nodes>'+''.join(f'<node id="n{i}" x="{i*200}" y="0"/>' for i in range(4))+'</nodes>')
        (DATA/'edges.xml').write_text('<edges>'+''.join(f'<edge id="e{i}" from="n{i}" to="n{i+1}" numLanes="1" speed="20"/>' for i in range(3))+'</edges>')
        subprocess.run([str(find_binary('netconvert')),'--node-files',str(DATA/'nodes.xml'),'--edge-files',str(DATA/'edges.xml'),'-o',str(DATA/'走廊.net.xml')],check=True)
        (DATA/'定位.csv').write_text('detector_id,edge_id,lane_id,pos_m\n'+''.join(f'd{i},e{i},e{i}_0,100\n' for i in range(3)))
        (DATA/'测量.csv').write_text('Detector;Time;qPKW;qLKW;vPKW;vLKW\n'+''.join(f'd{i};0;5;2;50;40\n' for i in range(3)))
    finally:
        for obj in (n,t,d):
            obj.doCleanups()
if __name__=='__main__':
    asyncio.run(fixtures())
