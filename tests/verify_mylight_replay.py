"""Offline verification of a real MyLight bundle. Never starts remote jobs."""
import csv
import json
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET



def check_signals(d, data, key):
    import traci
    import traci.constants as tc
    duration=data['end']-data['begin']
    expected={}
    for logic in ET.parse(d/(key+'.tls.add.xml')).getroot():
        states=[p.get('state') for p in logic for _ in range(int(float(p.get('duration'))))]
        assert len(states)==duration
        expected[logic.get('id')]=(logic.get('programID'),states)
    traci.start([shutil.which('sumo'),'-c',str((d/(key+'.sumocfg')).resolve()),
                 '--no-step-log','--no-warnings'],stdout=subprocess.DEVNULL)
    mismatched=programs=0
    try:
        ids=set(traci.trafficlight.getIDList())
        assert ids==expected.keys()
        for k in ids:
            traci.trafficlight.subscribe(k,[tc.TL_CURRENT_PROGRAM,tc.TL_RED_YELLOW_GREEN_STATE])
        for step in range(duration):
            traci.simulationStep()
            observations=traci.trafficlight.getAllSubscriptionResults()
            assert observations.keys()==ids
            for k,values in observations.items():
                pid,states=expected[k]
                programs+=int(values[tc.TL_CURRENT_PROGRAM]!=pid)
                mismatched+=int(values[tc.TL_RED_YELLOW_GREEN_STATE]!=states[step])
        return dict(tls=len(ids),seconds=duration,checked=duration*len(ids),
                    mismatch=mismatched,program_mismatch=programs)
    finally:
        traci.close()


def replay(d,key,ms,binary,adapt):
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)/'trips.xml'
        cmd=[binary,'-c',key+'.sumocfg','--no-step-log','--tripinfo-output',str(dest)]
        if adapt:
            # Match MyLight service_env.prepare_network on pre-1.20 SUMO. Only work on a copy.
            unsupported=set('container cable_car subway aircraft wheelchair scooter drone'.split())
            tree=ET.parse(d/'network.net.xml')
            for el in tree.iter():
                if unsupported.intersection(el.get('allow','').split()):
                    raise ValueError('This scene requires unsupported vehicle classes')
                denied=el.get('disallow','').split()
                if unsupported.intersection(denied):
                    remaining=[x for x in denied if x not in unsupported]
                    if remaining:
                        el.set('disallow',' '.join(remaining))
                    else:
                        del el.attrib['disallow']
            net=Path(tmp)/'compatible.net.xml'
            tree.write(net,encoding='utf-8',xml_declaration=True)
            cmd.extend(['--net-file',str(net),'--xml-validation','never'])
        proc=subprocess.run(cmd,cwd=d,capture_output=True,timeout=3600)
        err=proc.stderr.decode(errors='ignore')
        actual={e.get('id'):(float(e.get('depart')),float(e.get('arrival')),float(e.get('waitingTime')))
                for e in ET.parse(dest).getroot() if e.tag=='tripinfo'} if not proc.returncode else {}
    with (d/(key+'_trip.csv')).open(encoding='utf-8-sig') as f:
        remote={r['id']:(float(r['depart_sec']),float(r['arrival_sec']),float(r['wait_sec']))
                for r in csv.DictReader(f) if int(r['episode'])==0}
    return dict(exit_code=proc.returncode,remote=int(ms[0]['completed_vehicles']),csv_arrivals=len(remote),
                local=len(actual),same_trip=sum(remote.get(k)==v for k,v in actual.items()),
                same_arrival=sum(remote[k][1]==v[1] for k,v in actual.items() if k in remote),
                errors=[x[:170] for x in err.splitlines() if 'Error:' in x][:2],warnings=err.count('Warning:'))


def audit(d,args):
    p=d/'experiment.json'
    mode=args.mode
    out=args.output
    if out.exists():
        raise FileExistsError(out)
    data=json.loads(p.read_text(encoding='utf8'))
    with (d/'metrics_by_seed.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert data['seeds']==[42] and data['replay_seed']==42
    assert len(rows)==len(data['strategies'])
    result={}
    for a in data['strategies']:
        runs=[r for r in rows if r['strategy']==a]
        assert [int(r['seed']) for r in runs]==data['seeds']
        for metric in ['att','aql','awt','completion']:
            reported=next(x[metric] for x in data['summary'] if x['strategy']==a)
            actual=runs[0][metric]
            assert (float(actual) if actual else None)==reported
        key='signal_'+a
        assert ET.parse(d/(key+'.sumocfg')).find('random_number/seed').get('value')=='42'
        if mode=='tls':
            result[a]=check_signals(d,data,key)
        else:
            result[a]=replay(d,key,runs,args.sumo,args.adapt_116)
        print(d.name,a,result[a],flush=True)
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path,help='Folder containing experiment.json and its artifacts')
    parser.add_argument('output',type=Path,help='New JSON file for this check')
    parser.add_argument('--mode',choices=['tls','trips'],default='trips')
    parser.add_argument('--sumo',default=shutil.which('sumo'),help='SUMO executable for trips')
    parser.add_argument('--adapt-116',action='store_true',help='Prepare a temporary SUMO 1.16 network')
    options=parser.parse_args()
    if options.mode=='tls' and options.adapt_116:
        parser.error('Use --adapt-116 only in trips mode')
    audit(options.directory,options)
