"""Replay only validated model calls. Controls run separately. No live agent or DB writes."""
from clarify_live import *
from test_all_area_modes_execution import rn,httpx,OSM,REAL_ASYNC_CLIENT,patch
from backend.skill_runtime.runtime import SkillRuntime
from backend.uploads.parsing import parse_upload
import hashlib,uuid,traceback
def respond(request):
    if str(request.url).split('?')[0]==rn.NOMINATIM:
        return httpx.Response(200,json=[{'lon':'116.4005','lat':'39.9005','display_name':'Controlled offline district','boundingbox':['39.899','39.902','116.399','116.402']}])
    return httpx.Response(200,content=OSM,headers={'content-type':'application/xml'})
def bind(s,args,files):
    p=args.copy()
    if s==R and files:
        f=DATA/files['area']
        p.update(upload_id='test',bbox=parse_upload(f.read_bytes(),f.suffix)['bbox'])
    elif s not in (R,S):
        for role in ('source_file','other_file','demand_file'):
            if role in files:
                path=DATA/files[role]
                p[role]=str(path)
                if s not in (NQ,V):
                    p[role.replace('_file','_sha256')]=hashlib.sha256(path.read_bytes()).hexdigest()
        if s in (TE,TQ):p.update(network_id='net',demand_id='demand')
        if s in TRAFFIC_SKILLS.values():
            p.update(method=next(m for m,x in TRAFFIC_SKILLS.items() if x==s),
                     input_files={k:str(DATA/v) for k,v in files.items() if k!='source_file'})
    return p
def normalized(s,p):
    d=REG.get(s).parameter_model.model_validate(p).model_dump(mode='json')
    for k in ('vehicle_mix','allow','edge_ids','crop_edge_ids','keep_edge_ids'):
        if d.get(k):d[k].sort(key=str)
    return d
def grade(k,c,v,source=DIALOG):
    record=load(source/f'{k}-{v}.json')
    s=c['skill']
    out=dict(key=k,v=v,skill=False,mode=False,ready=False,correct=False)
    if record.get('error') or not record['steps']:
        return dict(out,reason=record.get('error','empty')),None
    obj=record['steps'][-1]['reply']
    a=obj.get('params') or {}
    target=c['params']
    out['skill']=s==obj.get('skill')
    out['ready']=obj.get('ask')=='' and record.get('complete',len(record['steps'])==len(turns(c,v)))
    try:
        files={r:record['refs'].get(id) for r,id in obj['files'].items()}
        out['mode']=out['skill'] and all(a.get(q)==target[q] for q in ('operation','area_mode','direction','engine','traffic_level') if q in target)
        if s in TRAFFIC_SKILLS.values():
            out['mode'] &= set(files)==set(c['files']) and all(q in a for q in ('vehicle_count','rate_vph') if q in target)
        if 'factor' in target:out['mode'] &= (float(a.get('factor',1))-1)*(target['factor']-1)>0
        if not out['skill']:return dict(out,reason='Skill'),None
        if not out['ready']:return dict(out,reason='未收齐提前结束' if not obj.get('ask') else '仍在追问'),None
        if files!=c['files']:return dict(out,reason='文件角色'),None
        if set(a)-set(target)-{'begin','end','seed','vehicle_class','arrival_process','engine','crs','limit','offset','include_pedestrians','tls_type','scale'}:
            return dict(out,reason='额外字段'),None
        p=bind(s,a,files)
        x,y=normalized(s,p),normalized(s,bind(s,target,files))
        diff=[z for z in y if x[z]!=y[z]]
        if diff:return dict(out,reason='参数:'+','.join(diff)),None
        return dict(out,correct=True,mode=True),p
    except Exception as exc:
        return dict(out,reason='格式:'+str(exc)[:160]),None
async def execute(runtime,sem,folder,k,c,v,kind):
    dest=folder/f'{k}-{v}.json'
    if dest.exists():return
    s=c['skill']
    out=dict(key=k,v=v)
    try:
        if kind=='controls':p=bind(s,c['params'],c['files'])
        else:
            source=DIALOG if kind=='baseline' else RUN/('cards' if kind=='split' else kind+'_input')
            if not (source/dest.name).exists():return
            out,p=grade(k,c,v,source)
        if p is not None:
            async with sem:
                # Simulated approval for isolated fixtures only. Never use paths from the model.
                directory=None if REG.get(s).read_only else RUN/'out'/uuid.uuid4().hex[:12]
                result=await runtime.invoke(s,p,directory)
                out.update(metadata=result.metadata,artifacts={k:str(z) for k,z in result.artifacts.items()})
    except Exception:
        out['failure']=traceback.format_exc()[-1000:]
        print(k,v,out['failure'][-250:],flush=True)
    save(dest,out)
async def main(kind,n):
    folder=RUN/kind
    folder.mkdir(exist_ok=True)
    runtime=SkillRuntime(SKILLS,traffic_cache_root=RUN/'cache')
    sem=asyncio.Semaphore(4)
    with patch.object(rn.httpx,'AsyncClient',lambda *a,**kw:REAL_ASYNC_CLIENT(*a,transport=httpx.MockTransport(respond),**kw)):
        await asyncio.gather(*(execute(runtime,sem,folder,k,c,v,kind) for v in range(1,n+1) for k,c in matrix().items()))
if __name__=='__main__':
    asyncio.run(main(sys.argv[1],int(sys.argv[2])))
