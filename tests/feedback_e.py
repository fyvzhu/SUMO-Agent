"""E. Fresh, evidence-gated dialogue, same fixtures, executor, simulator and evaluator as D."""
from feedback_loop import *
from functools import lru_cache

PROMPT_E = ENHANCED + """
额外返回 goal_evidence（原样摘录用户明确具体操作的短语，不能摘助手的话或文件名，没有则空串）、needs（仍缺的字段名数组，目标未定用goal，齐全用[]）。
先辨别具体目标和大类。大类即使附了文件也要先询问具体意图，不得推定默认查询、默认图、生成方式或默认修改操作。提问应有明确的选择范围，由你自行组织自然简洁的中文。不要让用户重复其已给信息。
每轮从用户原话重建参数，文件观察是已给材料的事实，先检查这些事实和允许的默认值能否解决问题。用过的文件仍有效。明确给出的标识直接用，勿让用户核实。单位自行换算。已选方式无须再问其他方式或选填项。对用户明确提出的可选要求也需落实。即使仍需询问也返回所有已知字段。
有诊断时，分析原提案和实际证据冲突的原因，判断应该修正参数、重选操作还是询问缺失信息，再返回一份完整决策。不得擅改目标或虚构答案。"""


@lru_cache(None)
def describe(name):
    path = (DATA / name).resolve()
    if path.parent != DATA.resolve():
        raise ValueError("invalid handle")
    if name.endswith('.csv'):
        with path.open(encoding='utf-8-sig') as fp:
            return dict(header=fp.readline().strip()[:200]), {}
    if name.endswith('.xml'):
        root = XML.parse(path).getroot()
        ids = {kind: {node.get('id') for node in root.iter(kind)}
               for kind in ['edge','lane','junction','vehicle']}
        return dict(root=root.tag, contents=sorted({n.tag for n in root})[:20]), ids
    return dict(format=path.suffix), {}


def observations(refs, utterances):
    tokens = set(re.findall(r'[\w.:-]+', '\n'.join(utterances), flags=re.ASCII))
    result = {}
    for token, name in refs.items():
        fact, ids = describe(name)
        matches = {k:sorted(tokens & pool)[:15] for k,pool in ids.items() if tokens & pool}
        result[token] = dict(fact, name=name, matched_ids=matches)
    return result


def category_only(text):
    """A conservative veto for generic verbs + domain alone, never selects an operation."""
    text = re.sub(r'F\d+\([^)]*\)', '', text)
    text = re.sub(r'请|帮我|麻烦|需要|我|希望|想要?|打算|一下|一份|一个|这次|协助|完成|任务|用|文件|已有|真实|新的?|'
                  r'路网|车流|查询|查|查看|画图|绘图|下载|生成|修改|调整|处理|分析|的|[\W_]', '', text)
    return not text


def gate(obj, refs, users):
    quote = obj.get('goal_evidence','')
    needs = obj.get('needs',[])
    goal = (isinstance(quote,str) and any(quote in u for u in users)
            and not category_only(quote) and not all(map(category_only, users)))
    if not goal or 'goal' in needs:
        if obj['ask'] and 'goal' in needs:
            return ''
        return '目标缺乏原话依据。核对具体操作的原文，若只有业务类别，先澄清具体目标。'
    if obj['tool']=='gen.detector' and 'route_pool' not in obj['files'] and any(
            re.search('提供的?候选|使用候选', u) for u in users):
        return '' if obj['ask'] else '明确指定的候选路线池尚未绑定。'
    try:
        check(obj, refs)
    except Exception as e:
        if obj['ask']:
            return ''
        return diagnostic(e)
    if obj['ask'] or needs:
        return '当前提案通过工具检查。检查是否在重复询问已有事实或可选项，若确有未解决的意图冲突请明确指出。'
    return ''


def decode(raw, refs, users, gate_fn, require_aux=True):
    obj = json.loads(raw)
    schema = dict(tool=str, ask=str, params=dict, files=dict)
    if require_aux:
        schema.update(needs=list, goal_evidence=str)
    if not isinstance(obj, dict):
        raise ValueError('需要JSON对象')
    for key, kind in schema.items():
        if not isinstance(obj.get(key),kind):
            raise ValueError(f'{key} 需为 {kind.__name__}')
    skill, fixed, _ = tools.get(obj['tool'],('',{},''))
    obj['skill'] = skill
    if any(obj['params'].get(k,v)!=v for k,v in fixed.items()):
        raise ValueError('操作与字段冲突')
    obj['params'].update(fixed)
    return obj, gate_fn(obj,refs,users)


require_auxiliary = True


async def decide_e(llm, rec, msg, internal):
    dialogue = []
    for step in rec['steps']:
        if not step['internal']:
            dialogue.append({'用户':step['user']})
        if step.get('asked'):
            dialogue.append({'助手':step['reply']['ask']})
    if not internal:
        dialogue.append({'用户':msg})
    users = [d['用户'] for d in dialogue if '用户' in d]
    ctx = dict(对话=dialogue,文件观察=observations(rec['refs'],users))
    if internal:
        ctx.update(诊断=msg,待复核提案=rec['steps'][-1]['raw'])
    for n in range(3):
        try:
            result = await llm.ainvoke([('system', PROMPT_E),('human',json.dumps(ctx,ensure_ascii=False))])
            break
        except Exception as e:
            rec.setdefault('transport',[]).append(type(e).__name__)
            if n==2:
                raise
            await asyncio.sleep(2**n)
    rec['tokens'] += (result.usage_metadata or {}).get('total_tokens',0)
    try:
        obj, issue = decode(result.content, rec['refs'], users, gate, require_auxiliary)
    except (ValueError,AttributeError,TypeError) as e:
        issue = '结构错误 '+diagnostic(e)
        obj = dict(ask='',tool='',skill='',params={},files={})
    rec['steps'].append(dict(user=msg,raw=result.content,reply=obj,internal=internal,issue=issue))
    return issue


async def interact(llm, rec, case, msg, internal=False):
    repeated = set()
    while True:
        issue = await decide_e(llm,rec,msg,internal)
        obj = last(rec)
        if issue:
            if issue in repeated or len(repeated)>=2:
                if not obj['ask']:
                    rec['error']='gate_blocked'
                return
            repeated.add(issue)
            msg,internal = issue,True
            continue
        if not obj['ask'] or turns_used(rec)>=7:
            return
        rec['steps'][-1]['asked']=True
        user = respond_to(case,rec,obj['ask'])
        if not user:
            return
        msg,internal = expose(user,rec['refs']),False


async def trial_e(llm, sem, key, case, v):
    name = f'{key}-{v}.json'
    dest = RUN/'E0'/name
    if dest.exists():
        return
    async with sem:
        start=time.monotonic()
        rec=dict(key=key,v=v,model=get_llm().model_name,refs={},steps=[],sent=[],tokens=0)
        try:
            await interact(llm,rec,case,expose(initial(case,v)[0],rec['refs']))
        except Exception as e:
            rec['error']=type(e).__name__
        rec.update(complete=not pending_after(case,rec),elapsed=round(time.monotonic()-start,2))
        save(dest,rec)
        print(name,len(rec['steps']),rec.get('error',''),flush=True)


async def collect():
    (RUN/'E0').mkdir(exist_ok=True)
    (RUN/'prompt_E.txt').write_text(PROMPT_E,encoding='utf8')
    llm=client()
    sem=asyncio.Semaphore(int(os.environ.get('EVAL_WORKERS',16)))
    jobs=[(k,c,v) for k,c in matrix().items() for v in range(1,7)]
    random.Random(2912).shuffle(jobs)
    await asyncio.gather(*(trial_e(llm,sem,*job) for job in jobs))


if __name__=='__main__':
    asyncio.run(collect())
