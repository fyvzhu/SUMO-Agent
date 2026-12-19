"""Opt-in public Unicorn integration run. Download XML data only, pinned to a git revision."""
import argparse
import asyncio
import json
import hashlib
import tempfile
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.infrastructure.sumo.network_edit import edit_network
from backend.infrastructure.logging import logger
from backend.infrastructure.sumo.network_topology import RoadTopology
from backend.skill_runtime.edit_models import EditParameters

REV = '1d2b0b8f842faa897ed09a89644a671931fab5ad'
GIT_BLOBS = {
    'arterial_network_4_4': 'f84764d613075de2151f3b29a667d7ac6d8b31a6',
    'cologne_network_8': '4f18b51c985798004608777b357681fea92ea477',
    'grid_network_4_4': '7f7cdd78146523020a952366b0cb9bf386e05152',
    'grid_network_5_5': '4eafd1bbf8c5d9a78d402263a2e2682b0d2eb4bf',
    'ingolstadt_network_21': '9e078d1ccac97abece1c7302787c5d428a9f7577',
    'monaco_network_30': 'bd503b8e24b3c230d562b1c9dd0a330fb3c7fa0c',
    'shaoxing_network_7': 'b6a83bdfd8d20a86b1c8fa2351421536976b5f58',
    'shenzhen_network_29': '8acf305be602f6b5aa5e8646e93219f43b047553',
}
CASES = [
    ('grid_network_4_4','A0A1',4),
    ('shaoxing_network_7','-E27.751',4), ('shaoxing_network_7','E34',6),
    ('shaoxing_network_7','E17',3), ('shaoxing_network_7','-E31.408',3),
    ('ingolstadt_network_21','201956821#1.68',5), ('ingolstadt_network_21','27920078#1',6),
    ('grid_network_5_5','np10_nt25',3), ('arterial_network_4_4','np13_nt13',3),
    ('monaco_network_30','-10071#5',3), ('cologne_network_8','-22917421#14',2),
    ('shenzhen_network_29','1052247923#2',4),
]

def profile(root, edge):
    turns = [set() for _ in root.find(f"edge[@id='{edge}']").findall('lane')]
    for c in root.findall(f"connection[@from='{edge}']"):
        turns[int(c.get('fromLane'))].add(c.get('dir'))
    return '|'.join(''.join(sorted(t)) or '-' for t in reversed(turns))

async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,help='Directory containing pinned XML named <scenario>.net.xml')
    parser.add_argument('--report',type=Path)
    args = parser.parse_args()
    records = []
    logger.remove()
    failures = 0
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        for i, (name,k,n) in enumerate(CASES):
            path = (args.cache or folder) / (name+'.net.xml')
            if not args.cache and not path.exists():
                stem = {'shaoxing_network_7':'fenglin_y2z_t','shenzhen_network_29':'osm'}.get(name,name)
                url = f'https://raw.githubusercontent.com/marmotlab/Unicorn/{REV}/maps/{name}/{stem}.net.xml'
                with urllib.request.urlopen(url,timeout=40) as download:
                    path.write_bytes(download.read())
            src = path.read_bytes()
            assert hashlib.sha1(b'blob '+str(len(src)).encode()+b'\0'+src).hexdigest()==GIT_BLOBS[name]
            params = EditParameters(source_file=str(path),source_sha256=hashlib.sha256(src).hexdigest(),
                                    operation='set_lane_count',edge_ids=[k],num_lanes=n)
            try:
                result = await edit_network(params,folder/str(i),SimpleNamespace(),'1.0')
                output = ET.parse(result.artifacts['network'])
                orig = ET.fromstring(src)
                def pairs(net):
                    return {(c.get('from'),c.get('to')) for c in net.findall('connection') if not c.get('from').startswith(':')}
                assert pairs(orig)==pairs(output)
                assert src == path.read_bytes()
                base = RoadTopology(orig,'passenger')
                edited = RoadTopology(output.getroot(),'passenger')
                assert base.graph == edited.graph, 'The set of legal passenger movements changed'
                assert base.diagnostics()==edited.diagnostics(), 'Topology diagnostics changed'
                assert len(output.find(f"edge[@id='{k}']").findall('lane'))==n
                assert result.metadata['validation']['sumo_load']['status']=='pass'
                report = result.metadata['validation']
                stats = report['connectivity']['classes']['passenger']
                comparison = stats['comparison']
                assert comparison['unexpected_lost']==comparison['unexpected_turns']==0, comparison
                for link in output.findall(f"connection[@from='{k}']"):
                    if link.get('tl'):
                        for phase in output.findall(f"tlLogic[@id='{link.get('tl')}']/phase"):
                            assert 0 <= int(link.get('linkIndex')) < len(phase.get('state'))
                routes = ET.Element('routes')
                cases = {(c.get('fromLane'),c.get('to')) for c in output.findall(f"connection[@from='{k}']")}
                for j,(lane,dest) in enumerate(sorted(cases)):
                    vehicle = ET.SubElement(routes,'vehicle',id=str(j),depart=str(j*10),departLane=lane)
                    ET.SubElement(vehicle,'route',edges=f'{k} {dest}')
                route_path = Path(temp)/'traffic.rou.xml'
                trip_path = Path(temp)/'trips.xml'
                ET.ElementTree(routes).write(route_path)
                driven = subprocess.run(['sumo','-n',str(result.artifacts['network']),'-r',str(route_path),
                    '--tripinfo-output',str(trip_path),'--end','600','--time-to-teleport','-1',
                    '--no-step-log','true'],capture_output=True,timeout=30)
                assert driven.returncode==0,driven.stderr.decode(errors='replace')[-250:]
                finished = ET.parse(trip_path).findall('tripinfo')
                assert cases and len(finished)==len(cases), (len(finished),len(cases))
                records.append(dict(network=name,edge=k,before=profile(orig,k),after=profile(output,k),
                                    vehicle_count=len(finished),quality=report['status'],
                                    passenger_graph_unchanged=True,comparison=comparison,
                                    prior_connectivity=base.diagnostics()['status']))
                print('trips',len(finished),'before/after',comparison['before'],comparison['after'],
                      'origins disconnected',stats.get('unexpected_count'),'probes',report['routeability'].get('routed'),end=' ')
                print(name,k,profile(orig,k),'->',profile(output,k),result.metadata['quality_status'],flush=True)
            except Exception as exc:
                print('FAIL',name,k,str(exc)[:220],getattr(exc,'log_stage',''),flush=True)
                failures+=1
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(dict(revision=REV,cases=records,failures=failures),
                                          indent=2,ensure_ascii=False),encoding='utf-8')
    return failures

if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
