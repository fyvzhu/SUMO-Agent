"""Run from repo root after clarify_cases.py. One fresh dialogue per trial, saved immediately."""
from clarify_matrix import *
from backend.infrastructure.llm import get_llm
from backend.service.path_inputs import split_paths, checked_input
import random, re, time

DIALOG=RUN/'dialogues'
DIALOG.mkdir(exist_ok=True)
def catalog():
    rows=[]
    seen=set()
    from backend.skill_runtime.registry import SkillSpec
    for name,spec in REG._specs.items():
        if not isinstance(spec, SkillSpec):
            continue
        doc=(SKILLS/name/'SKILL.md').read_text(encoding='utf-8-sig')
        desc=re.search(r'^description: (.+)',doc,re.M)[1]
        model=spec.parameter_model
        row=name+' '+desc
        if model not in seen:
            seen.add(model)
            fields=[]
            for key,f in model.model_fields.items():
                if key in ('network_id','demand_id','task_id','other_network_id','inputs','input_files','method','upload_id','plan_fingerprint','name_overlay','output_dir','target_bbox','osm_file','background_file') or 'sha256' in key or key.endswith('_file'): continue
                a=str(f.annotation)
                opts=re.findall("'([^']+)'",a) if 'Literal' in a else []
                fields.append(key+('='+ '/'.join(opts) if opts else '[]' if 'list[' in a else ''))
            row+=' 参数('+model.__name__+')：'+','.join(fields)
        else: row+=' 参数同'+model.__name__
        if name == TRAFFIC_SKILL:
            row+=' method 与对应文件：'+str(REQUIRED_ROLES)
        rows.append(row)
    return '\n'.join(rows)

PROMPT="""你是一个通过对话选择SUMO技能的助手。只输出一个JSON对象，字段为 rewrite(简短重述当前目标), skill(完整注册名，尚无法选时空字符串), ask(缺信息时自主提出具体中文问题，准备就绪则空字符串), params(业务字段对象), files(角色到文件代号的对象)。无历史默认资源。不虚构参数、文件和确认；保留跨轮已知事实，用新信息纠正。用户说得模糊时先澄清意图，不要擅选。可一次问相关缺项，不重复问，不问默认项。准备就绪后由服务端确认执行。操作填params.operation。只传显式字段，不传路径和后台字段，编号均为字符串，时间统一秒，百分数取0到100，factor是变化后的倍数。文件角色仅用files，代号如F1。除新建路网均需要source_file路网，比较另需other_file，车流查询/修改还需demand_file车流。真实路网按地名/中心半径/边界框或polygon,od_extent,taz_extent文件(area)，文件的bbox后台解析。简化网格需横纵路口数、间距米、每方向车道数。车流生成默认0到3600秒，随机需轻中重或总数或流率；道路OD需起终点及总数或流率，也可只给edge_od表；检测器编号或dfrouter需detectors，可选route_pool。文件角色："""+str(ROLE_LABELS)+"""
车流修改用count，指定OD增减还需起终点、时段、车型；vehicle_mix为[{vehicle_class,percentage}]。connections修改用[{from_edge,to_edge,from_lane,to_lane,action:add/delete}]。new_edge用{id,from_junction,to_junction,num_lanes,speed_kmh,name,geometry:straight,bidirectional:布尔}。路网查询visualize是查询入口，直接绘图用独立可视化技能。
"""+catalog()

def turns(case,v):
    goal,detail=case['goal'],case['detail']
    refs=[dict(source_file='路网',other_file='第二份路网',demand_file='车流',area='区域文件',**ROLE_LABELS)[role]+'用“'+str(DATA/f)+'”' for role,f in case['files'].items()]
    complete='，'.join(filter(None,[goal,detail]))
    parts='，'.join(refs)
    generic={NQ:'查询路网',NE:'修改路网',S:'生成路网',R:'下载真实路网',V:'路网画图',TQ:'查询车流',TE:'修改已有车流'}.get(case['skill'],'生成一份新车流')
    if v==1: return ['请帮我'+complete,parts] if parts else ['请帮我'+goal,detail]
    if v==2:return ['我需要'+goal,'。'.join(filter(None,[detail,parts]))]
    if v==3:return ['我想'+generic,complete]+([parts] if parts else [])
    if v==4:
        if len(refs)>1:return ['麻烦'+complete+'。'+refs[-1],'；'.join(refs[:-1])]
        if detail and parts:return [parts+'。想'+goal,detail]
        return ['打算'+generic,complete+'。'+parts]
    return ['这次'+complete+'。'+'；'.join(reversed(refs))]
def expose(text,refs):
    files,folders,_=split_paths(text)
    assert not folders
    for raw in files:
        path,_=checked_input(raw)
        key='F'+str(len(refs)+1)
        refs[key]=path.name
        text=text.replace(raw,key+'('+path.name+')')
    assert str(DATA) not in text
    return text

async def trial(llm,sem,key,case,v):
    out=DIALOG/f'{key}-{v}.json'
    if out.exists():return
    async with sem:
        start=time.monotonic()
        rec=dict(key=key,v=v,model=get_llm().model_name,refs={},steps=[],tokens=0)
        history=[('system',PROMPT)]
        try:
            for user in turns(case,v):
                msg=expose(user,rec['refs'])
                history.append(('human',msg))
                res=await llm.ainvoke(history)
                rec['tokens']+=(res.usage_metadata or {}).get('total_tokens',0)
                obj=json.loads(res.content)
                rec['steps'].append(dict(user=msg,reply=obj))
                history.append(('ai',res.content))
                if not obj['ask']:break
        except Exception as e:
            rec['error']=type(e).__name__
        rec['elapsed']=round(time.monotonic()-start,2)
        save(out,rec)
        print(key,v,len(rec['steps']),rec.get('error',''),rec['elapsed'],flush=True)
async def main():
    llm=get_llm().bind(response_format={'type':'json_object'},max_tokens=480)
    sem=asyncio.Semaphore(10)
    jobs=[(k,c,v) for v in range(1,6) for k,c in matrix().items()]
    random.Random(1123).shuffle(jobs)
    (RUN/'prompt.txt').write_text(PROMPT,encoding='utf8')
    await asyncio.gather(*(trial(llm,sem,*job) for job in jobs))
if __name__=='__main__': asyncio.run(main())
