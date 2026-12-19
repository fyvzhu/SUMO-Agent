"""Run from repo root. Pass optional .net.xml paths, otherwise generate two grids.
One hour per trial. SimSkill-style SUMO diagnostics, project-specific load labels.
"""
import asyncio
import csv
import hashlib
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.infrastructure.sumo.traffic_common import load_sumo_lib, tool, run_process
from backend.infrastructure.sumo.traffic_calibration import measure, classify_load, normalize_metrics
from backend.infrastructure.sumo.network_topology import demand_boundaries
from backend.skill_runtime.traffic_models import TrafficParameters
from backend.skill_runtime.runtime import SkillRuntime

RATIOS = dict(light=.2, medium=.8, heavy=1.5)


async def agent_routes(params, runtime, root, n):
    routes = root/'validated.rou.xml'
    await run_process(tool(runtime,'randomTrips.py') + [
        '-n',params.source_file,'-o',str(root/'trips.xml'),'--begin','0','--end','3600',
        '--period',str(3600/n),'--validate','--route-file',str(routes),'--seed',str(params.seed),
        '--trip-attributes','type="passenger" departLane="free" departSpeed="random" departPos="random_free"'])
    tree = ET.parse(routes)
    # Supply the passenger type normally provided by the external scenario.
    if tree.find("vType[@id='passenger']") is None:
        tree.getroot().insert(0,ET.Element('vType',id='passenger',vClass='passenger'))
        tree.write(routes, encoding='utf-8')
    return routes


async def experiment(runtime, source, work, label):
    net = load_sumo_lib(runtime).net.readNet(str(source))
    entries, exits = demand_boundaries(net,'passenger')
    edges = len(net.getEdges())
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    for method in ('agent','boundary_poisson'):
        for seed in (42,43,44):
            baseline = None
            for level, ratio in RATIOS.items():
                n = int(edges*ratio)
                if not n:
                    raise ValueError('AgentSUMO formula gives zero vehicles')
                root = work/f'{label}-{method}-{seed}-{level}'
                root.mkdir()
                data = dict(method='random',source_file=str(source),source_sha256=sha,rate_vph=n,seed=seed)
                if method == 'agent':
                    params = TrafficParameters(**data)
                    path = await agent_routes(params,runtime,root,n)
                    count = len(ET.parse(path).findall('vehicle'))
                    m = await measure(params,path,root/'load',runtime,planned=count)
                else:
                    result = await runtime.invoke('traffic-random-generation-skill',data,root/'job')
                    path = result.artifacts['routes']
                    m = result.metadata['validation']['load_metrics']
                paths = [r.get('edges').split() for r in ET.parse(path).iter('route')]
                boundary = sum(r[0] in entries and r[-1] in exits for r in paths)
                if level == 'light' and m['observed_vehicle_samples']:
                    baseline = m
                obs = normalize_metrics(m,baseline) if baseline else None
                grade = classify_load(obs) if obs else 'unobserved'
                yield dict(network=label,edges=edges,method=method,seed=seed,level=level,expected=n,
                           boundary_pairs=boundary,grade=grade,**{k:m[k] for k in
                           ('planned','inserted','completed','running','waiting_to_depart','mean_speed_mps',
                            'mean_time_loss_s','mean_waiting_time_s','halting_fraction','mean_queue_m',
                            'teleports','collisions','observed_vehicle_samples')})


async def main(work):
    runtime = SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=180,traffic_cache_root=work/'cache')
    networks = {}
    for lanes, length in [(1,100),(3,300)]:
        key = f'grid_{lanes}lane'
        result = await runtime.invoke('simplified-network-generation-skill',
            dict(nx=3,ny=3,road_length_m=length,lanes=lanes),work/key)
        networks[key] = result.artifacts['network']
    networks.update({Path(arg).stem:Path(arg).resolve() for arg in sys.argv[1:]})
    writer = None
    with (ROOT/'tests/agentsumo_demand_results.csv').open('w',encoding='utf-8',newline='') as stream:
        for key,source in networks.items():
            async for row in experiment(runtime,source,work,key):
                if writer is None:
                    writer = csv.DictWriter(stream,fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(main(Path(directory)))
