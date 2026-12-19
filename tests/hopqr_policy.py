"""Only dialogue, tool contracts and observed resources. Never read the answer sheet."""
import json
import re
from collections import defaultdict
from contextvars import ContextVar

import agent_variants as av
from agent_policy import clean, request, REVIEW

arm = ContextVar('variant')
baseline = av.driver.decide_e
catalog = av.catalog_for('I')
prompt = av.PROMPT_G + """
交付物边界：文字、统计或属性查询必须拿到业务结果，系统可附上地图，不能用绘图替代查询。q.visualize 只提供打开入口。
专门要求绘图或高亮用 draw.*，只说画图时先问想看什么。纯文字与暂不绘图遵从用户要求。
"""
columns = {
    'origin_edge,destination_edge':'edge_od', 'origin_lon,origin_lat':'od_data',
    'origin_zone,destination_zone':'od_matrix','source_edge,begin':'inflows',
    'from_edge,to_edge,probability':'turns','vehicle_id,timestamp':'gps',
    'detector_id,lane_id':'detectors','begin,end,count':'counts','detector,time,qpkw':'counts',
}


def facts(users, obs):
    by_role = defaultdict(list)
    for token, info in obs.items():
        role = {'net':'source_file','routes':'demand_file','tazs':'zones'}.get(info.get('root'))
        if 'taz' in info.get('contents', []):
            role = 'zones'
        fields = set(re.split('[,;]',info.get('header','').lower()))
        for signature, name in columns.items():
            if set(signature.split(',')) <= fields:
                role = name
        if role:
            by_role[role].append(token)
    text = '\n'.join(re.sub(r'F\d+\([^)]*\)', '', u) for u in users)
    # Only accept unambiguous quantities, never infer a missing preference.
    values = {}
    for field, pattern in (
        ('radius_km',r'半径(?:为|是)?\s*([\d.]+)\s*(公里|千米|米)'),
        ('interval',r'每(?:隔)?\s*([\d.]+)\s*(分钟|小时|秒)'),
        ('rate_vph',r'每小时\s*([\d.]+)\s*(辆)'),
        ('speed_kmh',r'(\d+(?:\.\d+)?)\s*(公里每小时|千米每小时|km/h|米每秒)'),
    ):
        found = {float(n)*{'米':.001,'分钟':60,'小时':3600,'米每秒':3.6}.get(unit,1)
                 for n, unit in re.findall(pattern,text) if re.fullmatch(r'\d+(?:\.\d+)?', n)}
        if len(found)==1:
            values[field]=found.pop()
    spans = set(re.findall(r'(\d+(?:\.\d+)?)\s*秒?\s*(?:至|到|–|~|-)\s*(\d+(?:\.\d+)?)\s*秒',text))
    if len(spans)==1:
        start,end=spans.pop()
        values.update(begin=float(start),end=float(end))
    amounts=set(re.findall(r'(?<![\d.])(\d+)\s*辆',text))
    if len(amounts)==1 and not re.search(r'每小时|辆/小时',text):
        values['count']=int(amounts.pop())
    return dict(按内容识别的候选文件=dict(by_role),明确数量及换算=values), text


def bind_evidence(obj,state):
    op=obj['tool']
    if op not in catalog:
        return
    allowed={x.lstrip('?@').removesuffix('[]') for f in catalog[op][1] for x in f.split('|')}
    for role,tokens in state['按内容识别的候选文件'].items():
        if role=='demand_file' and op=='gen.detector':
            role='route_pool'
        if role in allowed and len(tokens)==1 and not (role=='source_file' and 'other_file' in allowed):
            obj['files'].setdefault(role,tokens[0])
    for key,value in state['明确数量及换算'].items():
        if key=='count' and op in ('gen.random','gen.od_pair'):
            key='vehicle_count'
        if key in allowed:
            obj['params'].setdefault(key,value)


def conflict(obj,text,state):
    op, args=obj['tool'],obj['params']
    if obj['ask']:
        return ''
    if re.search(r'按.*名称|路名|叫做|名字',text) and op=='q.summary':
        return '名称检索不能仅返回全网概况'
    if re.search('高亮|绘制|连接图|差异图|底图',text) and not re.search('不画|不绘|无需|入口|不要|文字',text):
        if op.startswith('q.'):
            return '明确要求绘图，需要对应的绘图操作'
    if op.startswith('draw.') and re.search('文字|暂不绘图|不要画|只要入口',text):
        return '检查文字查询与单独绘图的区别'
    if op.startswith('change.'):
        inc,dec=bool(re.search('增加|新增|追加|增添',text)),bool(re.search('减少|削减|删减|去掉',text))
        if inc!=dec:
            if 'direction' in args and args['direction']!=('increase' if inc else 'decrease'):
                return '增减方向与用户要求相反'
            if 'factor' in args and (float(args['factor'])-1)*(1 if inc else -1)<=0:
                return '缩放倍数与用户指定的增减方向不符'
        if op.startswith('change.scale_') and re.search('总[量数].{0,4}不变|绕行',text):
            return '缩放会改变车辆总数，需核实是否要求绕行'
    for k,value in state['明确数量及换算'].items():
        if k in args and float(args[k])!=value:
            return '核对数值、单位和是否有更正 '+k
    return ''


def assess(raw,a,refs,users,state,text):
    try:
        if a in 'QR':
            raw=clean(raw,catalog)
        obj,issue=av.decode(raw,refs,users,lambda *_:'',False)
        if a in 'PQR':
            bind_evidence(obj,state)
        if a in 'QR':
            problem=conflict(obj,text,state)
            if problem:
                return obj,'[语义] '+problem
            if not obj['ask'] and av.category_only(re.sub('这份|能|吗|可以|一下|呢','',text)):
                return obj,'[语义] 只有类别，请先澄清具体操作'
        return obj,av.semantic(obj,refs,users)
    except (KeyError,ValueError,TypeError,AttributeError) as exc:
        return dict(tool='',ask='',params={},files={},skill=''),'结构错误 '+av.diagnostic(exc)


async def decide(llm,rec,msg,internal):
    a=arm.get()
    if a=='H':
        return await baseline(llm,rec,msg,internal)
    dialogue=[]
    for s in rec['steps']:
        if not s['internal']:
            dialogue.append({'用户':s['user']})
        if s.get('asked'):
            dialogue.append({'助手':s['reply']['ask']})
    if not internal:
        dialogue.append({'用户':msg})
    users=[x['用户'] for x in dialogue if '用户' in x]
    refs=rec['refs']
    obs=av.observations(refs,users)
    state,text=facts(users,obs)
    ctx=dict(对话=dialogue,文件观察=obs)
    if a!='O':
        ctx['已知事实']=state
    if internal:
        ctx.update(诊断=msg,待复核提案=rec['steps'][-1]['raw'])
    raw=await request(llm,rec,prompt,ctx)
    step=dict(user=msg,internal=internal)
    if a!='O':
        step['facts']=state
    def parse(proposal):
        return assess(proposal,a,refs,users,state,text)
    obj,issue=parse(raw)
    if a=='R' and (issue.startswith('[语义]') or (issue and internal) or
                   re.search('冲突|不能复用|角色无效|所选工具必填参数已齐',issue)):
        review=dict(trigger=issue,proposal=raw,issue=issue,changed=False)
        step['review']=review
        try:
            alt=await request(llm,rec,prompt+'\n'+REVIEW,dict(ctx,主决策=raw,问题=issue))
            review['raw']=alt
            if json.loads(alt).get('accept') is not True:
                other,err=parse(alt)
                review['diagnosis']=err
                if not err:
                    raw,obj,issue=alt,other,''
                    review['changed']=True
        except Exception as exc:
            review['error']=type(exc).__name__
    step.update(raw=raw,reply=obj,issue=issue)
    rec['steps'].append(step)
    return issue
