"""Stricter follow-up test. Replay identical prefixes from B, ask the live model on divergence."""
from clarify_cards import *
import copy

ADAPT=RUN/'adaptive_input'
ADAPT.mkdir(exist_ok=True)
FILE_KEYS={
    'source_file':r'路网|网络|\.net|source_file|net\.xml',
    'other_file':r'另一|第二|两个|两份|两张|其他路网|other_file|对比.*网|新路网|版本',
    'demand_file':r'车流|需求|车辆.*文件|rou\.xml|demand_file|路线文件',
    'area':r'区域|范围|边界|分区|多边形|OD|area|geojson|csv',
    'edge_od':r'起终点|表格|csv|od|数据文件',
    'od_data':r'坐标|表格|csv|od|数据文件',
    'zones':r'taz|分区|zones','od_matrix':r'矩阵|OD表|od_matrix',
    'inflows':r'流量|入口|inflows','turns':r'转向|比例|turns',
    'counts':r'计数|流量|测量|统计|counts','route_pool':r'候选|路线|路径池|route_pool',
    'detectors':r'检测器.*(映射|位置|定义|配置)|映射|detectors','gps':r'gps|轨迹|定位',
}
DETAIL_KEYS={
    S:'网格|行|列|间距|车道|规模|长|宽|参数|路口',
    R:'地名|名[字称]|地点|坐标|经纬|半径|范围|区域|边界|城市|位置|参数|地区|地方|哪里|地址|bbox',
    NQ:'道路|车道|路口|编号|名称|ID|关键字|关键词|路名',
    NE:'道路|车道|路口|编号|名称|ID|限速|权限|连接|保留|起点|参数|路段|速度|起终点',
    TQ:'编号|哪辆|车辆ID|车辆 ID|路口|道路|进口|路段|车号|vehicle_id|junction|edge',
    TE:'多少|车型|辆数|数量|比例|倍数|系数|百分|幅度|道路|路段|起点|起终点|OD|时段|类别|增减|规模|参数|缩放|几辆|绕行',
}
def prepare(c,v):
    start,*rest=turns(c,v)
    remaining='。'.join(rest)
    pending={}
    if c['goal'] in remaining:pending['goal']=c['goal']
    if c['detail'] and c['detail'] in remaining:pending['detail']=c['detail']
    refs=turns(c,5)[0].split('。')[-1].split('；')
    for role,raw in zip(reversed(c['files']),refs):
        if raw in remaining:pending[role]=raw
    assert bool(rest)==bool(pending)
    return start,pending
def answer(c,ask,pending):
    if 'goal' in pending and re.search('哪|什么|具体|如何|内容|希望|需求|操作|模式|方面|目的|类型|方式|选择|目标|类型|功能|对象',ask):
        return pending.pop('goal')
    if 'detail' in pending and re.search(DETAIL_KEYS.get(c['skill'],'轻|程度|流率|起终点|起点|流量|强度|规模|辆|数量|OD|需求|总数|参数'),ask,re.I):
        return pending.pop('detail')
    for role in pending:
        if role in FILE_KEYS and re.search(FILE_KEYS[role],ask,re.I) and re.search('路径|文件|提供|上传|xml|csv|数据|地址|给出|发送|选择|指定',ask,re.I):
            return pending.pop(role)
    return None

async def trial(llm,sem,k,c,v):
    dest=ADAPT/f'{k}-{v}.json'
    if dest.exists():return
    async with sem:
        old=load(CARDS/dest.name)
        rec=dict(key=k,v=v,model=get_llm().model_name,refs={},steps=[],tokens=0,cached=0)
        start=time.monotonic()
        history=[('system',PROMPT2)]
        user,pending=prepare(c,v)
        try:
            for i in range(7):
                msg=expose(user,rec['refs'])
                history.append(('human',msg))
                if i==rec['cached'] and i<len(old['steps']) and msg==old['steps'][i]['user']:
                    obj=copy.deepcopy(old['steps'][i]['reply'])
                    obj.pop('skill')
                    for field in tools.get(obj['tool'],('',{},''))[1]:obj['params'].pop(field)
                    history.append(('ai',json.dumps(obj,ensure_ascii=False)))
                    rec['cached']+=1
                else:
                    result=await llm.ainvoke(history)
                    rec['tokens']+=(result.usage_metadata or {}).get('total_tokens',0)
                    obj=json.loads(result.content)
                    history.append(('ai',result.content))
                s,fixed,_=tools.get(obj['tool'],('',{},''))
                obj['skill']=s
                if any(t in obj['params'] and obj['params'][t]!=w for t,w in fixed.items()):
                    raise ValueError('inconsistent tool')
                obj['params'].update(fixed)
                rec['steps'].append(dict(user=msg,reply=obj))
                if not obj['ask']:break
                user=answer(c,obj['ask'],pending)
                if not user:
                    rec['unmatched']=list(pending)
                    break
        except Exception as e:rec['error']=type(e).__name__
        rec.update(complete=not pending,elapsed=round(time.monotonic()-start,2))
        save(dest,rec)
        print(k,v,len(rec['steps']),rec.get('error',''),flush=True)
async def adaptive():
    llm=get_llm().bind(response_format={'type':'json_object'},max_tokens=480)
    sem=asyncio.Semaphore(10)
    jobs=[(k,c,v) for v in range(1,6) for k,c in matrix().items()]
    random.Random(1123).shuffle(jobs)
    await asyncio.gather(*(trial(llm,sem,*job) for job in jobs))
if __name__=='__main__':asyncio.run(adaptive())
