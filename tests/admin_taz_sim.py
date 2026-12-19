"""Exercise the unchanged taz_od skill and count actual vehicle arrivals."""
import asyncio
from collections import Counter
import csv
import hashlib
import json
import subprocess
import sys
from uuid import uuid4
from xml.etree import ElementTree as ET
from admin_taz_trial import BASE, OUT, PLACES, analyze, SkillRuntime, TRAFFIC_SKILLS, HERE, find_binary


def connected_zone_file(folder, net, mapping):
    from backend.infrastructure.sumo.network_topology import (external_edges, turn_graph, reverse_graph,
                                                            strong_components, reachable)
    root = ET.parse(net).getroot()
    graph = turn_graph(root,external_edges(root),'passenger')
    del root
    reverse = reverse_graph(graph)
    _, rank = strong_components(graph, reverse)
    largest = Counter(rank.values()).most_common(1)[0][0]
    core = {e for e in rank if rank[e] == largest}
    sources, sinks = reachable(reverse,core), reachable(graph,core)
    safe = ET.Element('tazs')
    with (folder/'usable.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['zone_id','sources','sinks'])
        for key in sorted(set(mapping.values())):
            edges = {e for e,k in mapping.items() if k==key}
            writer.writerow([key,len(edges & sources),len(edges & sinks)])
            if not edges & sources or not edges & sinks:
                raise ValueError('No suitable sources/sinks for '+key)
            zone = ET.SubElement(safe,'taz',id=key)
            for tag, roles in [('tazSource',sources),('tazSink',sinks)]:
                for edge in sorted(edges & roles):
                    ET.SubElement(zone,tag,id=edge,weight='1')
    dest = folder/'connected.taz.xml'
    ET.ElementTree(safe).write(dest,encoding='utf-8',xml_declaration=True)
    return dest


async def simulate(name, connected=False):
    folder=OUT/name
    meta=json.loads((folder/'report.json').read_text(encoding='utf8'))
    if not meta['level']:
        return
    net=BASE/meta['net']
    zones=folder/'zones.taz.xml'
    mapping={e:z.get('id') for z in ET.parse(zones).findall('taz') for e in z.get('edges').split()}
    if connected:
        zones = connected_zone_file(folder,net,mapping)
    ids=sorted(set(mapping.values()))
    matrix=folder/'synthetic_od.csv'
    # One cyclic OD per zone. This tests the pipeline, not real observed demand.
    pairs=Counter({(a,b):5 for a,b in zip(ids,ids[1:]+ids[:1])})
    with matrix.open('w',encoding='utf8',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['origin_zone','destination_zone','begin','end','vehicle_count'])
        for (a,b),count in pairs.items():
            writer.writerow([a,b,0,600,count])
    runtime=SkillRuntime(HERE.parent/'backend/sumo_skills',timeout_seconds=180)
    params=dict(method='taz_od',source_file=str(net),source_sha256=hashlib.sha256(net.read_bytes()).hexdigest(),
                input_files={'zones':str(zones),'od_matrix':str(matrix)},begin=0,end=600,seed=42)
    trial=dict(requested=sum(pairs.values()),od_pairs=len(pairs))
    try:
        run=folder/uuid4().hex
        result=await runtime.invoke(TRAFFIC_SKILLS['taz_od'],params,run)
        routes=result.artifacts['routes']
        paths=[v.find('route').get('edges').split() for v in ET.parse(routes).findall('vehicle')]
        actual=Counter((mapping[p[0]],mapping[p[-1]]) for p in paths)
        trial.update(generated=len(paths),exact_od=(pairs==actual),run=run.name)
        if pairs!=actual:
            raise ValueError('OD mismatch')
        arrivals=run/'arrivals.xml'
        proc=subprocess.run([find_binary('sumo',runtime.sumo_home),'-n',net,'-r',routes,
                             '--end','7200','--tripinfo-output',arrivals,'--time-to-teleport','-1',
                             '--no-step-log','true','--seed','42'],capture_output=True,timeout=180)
        if proc.returncode:
            raise ValueError(proc.stderr.decode('utf8','replace')[-300:])
        trips=ET.parse(arrivals).findall('tripinfo')
        trial.update(arrived=len(trips),latest=max(float(t.get('arrival')) for t in trips))
    except Exception as exc:
        trial['error']=str(exc)[:500]
    print(name,trial,flush=True)
    (folder/('connected.json' if connected else 'simulation.json')).write_text(json.dumps(trial,ensure_ascii=False,indent=2),encoding='utf8')


if __name__=='__main__':
    connected = '--connected' in sys.argv
    for place in [a for a in sys.argv[1:] if a!='--connected'] or PLACES:
        if not connected:
            analyze(place)
        asyncio.run(simulate(place,connected))
