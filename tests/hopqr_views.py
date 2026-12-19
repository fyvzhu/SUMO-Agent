"""Validate automatic secondary maps independently of the primary score."""
import asyncio
import csv
from hashlib import sha256
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from hopqr_run import RUN, av, label, interrupted


async def main():
    rt=av.SkillRuntime(av.SKILLS,traffic_cache_root=RUN/'cache')
    maps=RUN/'maps'
    maps.mkdir(exist_ok=True)
    rows=[]
    for extra in [False,True]:
        for a in 'OPQR':
            base=label(a,extra)
            for p in sorted((RUN/base).glob('*.json')):
                rec=av.load(p)
                folder=base
                if interrupted(rec) and (RUN/('run_'+base+'_retry')/p.name).exists():
                    folder+='_retry'
                    rec=av.load(RUN/folder/p.name)
                o=av.load(RUN/('run_'+folder)/p.name)
                if not o['invoked'] or o['issue'] or not o.get('metadata'):
                    continue
                obj=rec['steps'][-1]['reply']
                skill=obj['skill']
                if skill not in (av.S,av.R,av.NQ,av.NE):
                    continue
                text=' '.join(s['user'] for s in rec['steps'] if not s['internal'])
                if re.search('文字|暂不绘图|只要入口|不画|不绘|不要画',text):
                    continue
                opt={'operation':'network'}
                row=dict(arm=a,extra=int(extra),case=p.stem,ok=0,error='',map='')
                rows.append(row)
                try:
                    if skill==av.NQ:
                        path=av.DATA/rec['refs'][obj['files']['source_file']]
                        data=o['metadata']['result']
                        for field,op in [('edge_ids','edges'),('junction_ids','junctions')]:
                            if data.get(field):
                                opt={'operation':op,field:data[field]}
                                break
                    else:
                        path=Path(o['artifacts']['network'])
                    content=path.read_bytes()
                    key=sha256(content+json.dumps(opt,sort_keys=True).encode()).hexdigest()
                    dest=maps/(key+'.json')
                    if not dest.exists():
                        result=await rt.invoke(av.V,dict(opt,source_file=str(path)),None)
                        dest.write_text(json.dumps(result.metadata['result'],ensure_ascii=False),encoding='utf8')
                    view=av.load(dest)
                    ids={e.attrib['id'] for e in ET.fromstring(content).findall('edge') if not e.get('function')}
                    assert ids and ids=={e['id'] for e in view['edges']},'edge set'
                    assert all(e['shape'] for e in view['edges']),'geometry'
                    assert set(opt.get('edge_ids',[]))<=set(view['selected_edges']),'highlight edges'
                    assert set(opt.get('junction_ids',[]))<=set(view['selected_junctions']),'highlight junctions'
                    row.update(ok=1,map=dest.name)
                except Exception as exc:
                    row.update(error=type(exc).__name__+' '+str(exc)[:150])
    with (RUN/'views.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print('verified',sum(r['ok'] for r in rows),'/',len(rows))


if __name__=='__main__':
    asyncio.run(main())
