"""Visible dialogue only. No simulator, pending fields or access to expected decisions."""
import asyncio
import json
import re
import feedback_e as driver
from feedback_f import screen


def clean(raw,catalog):
    """Lossless shape repairs only, before schema validation."""
    d=json.loads(raw)
    args=d['params']
    files=d['files']
    fields=catalog.get(d['tool'],('',[]))[1]
    for field in fields:
        for f in field.lstrip('?').split('|'):
            key=f.lstrip('@').removesuffix('[]')
            if f.startswith('@') and key in args:
                if key in files and args[key]!=files[key]:
                    raise ValueError('文件引用冲突 '+key)
                files[key]=args.pop(key)
            if f.endswith('[]') and key.endswith('_ids') and isinstance(args.get(key),str):
                args[key]=[args[key]]
    return json.dumps(d,ensure_ascii=False)


def layered(obj,refs,users):
    text='\n'.join(re.sub(r'F\d+\([^)]*\)','',u) for u in users)
    op=obj['tool']
    ask=obj['ask']
    if not ask and op.startswith('q.') and re.search('绘制|画图|高亮|底图|差异图|连接图',text) and not re.search(
            '入口|不用画|不画|无需|不要|仅文字',text):
        return '[输出不符] 核对是否要求实际绘图，绘图时保留定位参数并给view=map。'
    if not ask and op=='draw.network' and re.search('高亮|连接图|差异图',text):
        return '[目标冲突] 全图无法表达指定重点。核实范围与所需标识，重选对应操作。'
    check_obj=dict(obj,needs=[])
    if ask and op=='gen.detector':
        check_obj['ask']=re.sub(r'(无需|不需[要]?|不用).{0,6}映射','已知',ask)
    why=screen(check_obj,refs,users,strict=False)
    if not why:
        return ''
    if why.startswith('所选工具'):
        if re.search('冲突|多个同名|有歧义',ask):
            return ''
        return '[追问复核] '+why
    if why.startswith('仅有类别'):
        return '[目标不明] 必须先问具体业务目标，文件本身不能表明操作。'
    if re.search('文件|角色|引用|计数表|映射',why):
        return '[资源] '+why+' 依据表头和根节点重排文件角色，禁止猜测。'
    return '[参数] '+why


def assess(raw,catalog,refs,users,advanced):
    try:
        if advanced:
            raw=clean(raw,catalog)
        return driver.decode(raw,refs,users,layered if advanced else driver.gate,False)
    except (KeyError,ValueError,AttributeError,TypeError) as exc:
        issue='结构错误 '+driver.diagnostic(exc)
        if advanced:
            ids=[x['matched_ids'] for x in driver.observations(refs,users).values() if x['matched_ids']]
            if ids and '_id' in issue:
                issue='[参数] '+issue+' 原话与文件匹配的编号 '+str(ids)[:220]
            elif '文件' in issue:
                issue='[资源] '+issue
            else:
                issue='[结构] '+issue
        return dict(ask='',tool='',skill='',params={},files={}),issue


REVIEW="""你是独立的SUMO任务复核专家，负责核实意图和操作契约。你无权执行或确认。
审查主决策是否忠实于用户，必要信息是否已给，工具、单位、文件角色、图或文字是否一致。
以原话和文件证据为准。不要因缺少可选项或重述措辞而修改，也不能补造条件。
如果主决策合理只返回 {"accept":true}。有具体错误时直接返回替换主决策的完整JSON，含tool,params,files,ask,rewrite，不要外层包装。"""


def risk(obj,issue,internal,state,users):
    if issue or internal:
        return '诊断'
    prior=state['未核实草稿不得覆盖用户事实']
    if prior.get('tool') and obj['tool'] and prior['tool']!=obj['tool'] and not obj['tool'].startswith('draw.'):
        return '操作切换'
    if obj['ask']:
        if prior.get('待澄清')==obj['ask'] or re.search('再次|确认|核实',obj['ask']):
            return '疑似重复询问'
    elif len(obj['files'])>2 or re.search('比例|绕行|单向|高亮|连接|权限|改为|改成', ''.join(users)):
        return '复杂参数或文件'
    return ''


def ledger(dialogue, observed, steps):
    facts=[]
    for pos, text in enumerate((x['用户'] for x in dialogue if '用户' in x),1):
        msg=re.sub(r'F\d+\([^)]*\)', '', text)
        facts.append(dict(轮次=pos,引用=re.findall(r'F\d+(?=\()',text),
                          数量及单位=re.findall(r'[+-]?\d+(?:\.\d+)?(?:公里|千米|米|分钟|秒|辆|%|％)?',msg),
                          非文件原话=msg))
    bindings={}
    for token, fact in observed.items():
        role={'net':'路网','routes':'车流或候选路线'}.get(fact.get('root'),fact.get('header','其他'))
        bindings[token]=dict(内容=role,原话中已匹配ID=fact['matched_ids'])
    drafts={}
    for s in steps:
        if not s.get('asked'):
            continue
        try:
            prev=json.loads(s['raw'])
            if prev.get('tool')!=drafts.get('tool'):
                drafts=dict(tool=prev.get('tool'),params={},files={})
            for field in ('params','files'):
                drafts[field].update(prev[field])
            drafts['待澄清']=prev['ask']
        except (KeyError,AttributeError,TypeError,ValueError):
            drafts={}
    return dict(用户事实按时间排列以最新更正为准=facts,文件证据=bindings,未核实草稿不得覆盖用户事实=drafts)


async def request(llm,rec,system,ctx):
    for attempt in range(3):
        try:
            result=await llm.ainvoke([('system',system),('human',json.dumps(ctx,ensure_ascii=False))])
            rec['tokens']+=(result.usage_metadata or {}).get('total_tokens',0)
            return result.content
        except Exception as exc:
            rec.setdefault('transport',[]).append(type(exc).__name__)
            if attempt==2:
                raise
            await asyncio.sleep(2**attempt)


def policy(arm,catalog):
    async def decide(llm,rec,msg,internal):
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
        obs=driver.observations(refs,users)
        state=ledger(dialogue,obs,rec['steps'])
        ctx=dict(对话=dialogue,文件观察=obs,任务状态=state)
        if internal:
            ctx.update(诊断=msg,待复核提案=rec['steps'][-1]['raw'])
        raw=await request(llm,rec,driver.PROMPT_E,ctx)
        step=dict(user=msg,internal=internal,ledger=state)
        obj,issue=assess(raw,catalog,refs,users,arm>='L')
        trigger=risk(obj,issue,internal,state,users)
        if arm=='N' or (arm=='M' and trigger):
            review=dict(trigger=trigger or '常规',proposal=raw,issue=issue,changed=False)
            step['review']=review
            try:
                other=await request(llm,rec,driver.PROMPT_E+'\n'+REVIEW,
                                    dict(对话=dialogue,文件观察=obs,主决策=raw,问题=issue or (msg if internal else '')))
                review['raw']=other
                if json.loads(other).get('accept') is not True:
                    alt,err=assess(other,catalog,refs,users,True)
                    review['diagnosis']=err
                    if not err:
                        raw,obj,issue=other,alt,''
                        review['changed']=True
            except Exception as exc:
                review['error']=type(exc).__name__
        step.update(raw=raw,reply=obj,issue=issue)
        rec['steps'].append(step)
        return issue
    return decide
