"""Paired H-N comparison. Runs offline after the experiment and any transport reruns."""
import csv
import sys
import json
import random
import statistics
from collections import Counter
from feedback_score import evaluate, matrix, RUN, load, tally, initial, expose, respond_to, pending_after
from agent_variant_retry import interrupted


def replay(rec,case):
    state=dict(sent=[],v=rec['v'])
    refs={}
    prev=None
    for step in rec['steps']:
        if not step['internal']:
            user=initial(case,state['v'])[0] if prev is None else respond_to(case,state,prev['ask'])
            assert user and expose(user,refs)==step['user'], (rec['key'],rec['v'])
        prev=step['reply']
    assert refs==rec['refs'] and set(state['sent'])==set(rec['sent'])
    assert rec['complete']==(not pending_after(case,state))


def trial(a,key,case,v):
    fn=f'{key}-{v}.json'
    orig=load(RUN/a/fn)
    folder=a+'_retry' if interrupted(orig) and (RUN/('run_'+a+'_retry')/fn).exists() else a
    rec=orig if folder==a else load(RUN/folder/fn)
    assert (key,v,'qwen3.5-plus')==(rec['key'],rec['v'],rec['model'])
    row=evaluate(folder,key,case,v)
    if not interrupted(rec):
        replay(rec,case)
    initial_pass=row['success'] if folder==a else evaluate(a,key,case,v)['success']
    steps=rec['steps']
    reviews=[s['review'] for s in steps if 'review' in s]
    assert a!='N' or len(reviews)==len(steps)
    end=steps[-1] if steps else {}
    row.update(arm=a,archive=folder,original=initial_pass,limited=int(interrupted(orig)),
               outstanding=int(interrupted(rec)),transport=len(orig.get('transport',[])),
               hit_limit=int(row['turns']>=7),
               elapsed=round(rec['elapsed'],2),reviews=len(reviews),interventions=sum(r['changed'] for r in reviews),
               review_errors=sum('error' in r for r in reviews),
               triggers=' / '.join(r['trigger'] for r in reviews),
               calls=len(steps)+len(reviews),internal=sum(s['internal'] for s in steps),
               diagnosed=int(any(s.get('issue') or s.get('review',{}).get('issue') for s in steps)),
               last_issue=end.get('issue',''),rejected=int(rec.get('error')=='gate_blocked'),
               complete=int(rec['complete']),false_start=int(row['invoked'] and not row['exact']),
               repeated=int(len([s for s in steps if s.get('asked')])>
                            len({s['reply']['ask'] for s in steps if s.get('asked')})))
    if row['rejected']:
        row['reason']='校验终止'
    return row


def paired(left,right):
    pairs=Counter((a['success'],b['success']) for a,b in zip(left,right,strict=True))
    assert all((a['key'],a['v'])==(b['key'],b['v']) for a,b in zip(left,right))
    delta=Counter()
    for a,b in zip(left,right):
        delta[a['key']]+=b['success']-a['success']
    rng=random.Random(461)
    diffs=sorted(sum(rng.choices(list(delta.values()),k=len(delta)))*100/len(left) for _ in range(5000))
    return [pairs[0,1],pairs[1,0],pairs[1,1],pairs[0,0],
            f'{100*(pairs[0,1]-pairs[1,0])/len(left):+.2f}',f'{diffs[124]:+.2f} 至 {diffs[4874]:+.2f}']


def report(arms):
    cases=matrix()
    assert len(cases)==62
    allrows={}
    for a in arms:
        allrows[a]=[trial(a,k,c,v) for k,c in cases.items() for v in range(1,7)]
        subset=[x for x in allrows[a] if x['v']!=5]
        print(a,tally(subset),tally(allrows[a]),Counter(r['reason'] for r in subset if r['reason']),flush=True)
    title='variants_'+arms
    rows=sum(allrows.values(),[])
    with (RUN/(title+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    g={a:[x for x in allrows[a] if x['v']!=5] for a in arms}
    lines=['# SUMO Agent 自主澄清对照测试 '+arms,'',
           'H 读取上轮存档，I 至 N 独立调用 qwen3.5-plus。每组 62 个场景各五种多轮输入和一种完整指令。测试采用模拟用户和受控文件，实际调用 Skill，地理编码和 OSM 使用固定响应。测试授权与正式确认流程隔离。没有测试真实用户、正式数据库、网页或在线下载。','',
           'I 对操作单独声明字段和约束，J 将五个绘图操作合入查询并复用底层绘图实现，K 增加结构化状态，L 分类反馈和无损格式修正。M、N 分别在 L 上按需或逐步调用同模型的第二个复核角色。','',
           '达标需模拟用户已给出必要事实、最终结束追问、选对 Skill 且归一化参数和文件匹配，并实际执行且通过结果检查。评分与 H 相同，终止异常按未选对计。每条非中断对话回放核对用户输入。每轮最多两次内部修正，重复诊断提前结束。用户最多七轮。五种输入有差异，不能当作同一句独立重复五次。']
    def line(*vals):
        lines.append('|'+'|'.join(map(str,vals))+'|')
    def section(name,*cols):
        lines.extend(['','## '+name,''])
        line(*cols)
        line(*(['---']*len(cols)))
    section('任务结果','组','多轮 Skill','多轮模式','多轮参数文件','多轮达标','完整指令','全部','62 个场景五种全过')
    for a,x in g.items():
        line(a,tally(x,'skill'),tally(x,'mode'),tally(x,'exact'),tally(x),tally([r for r in allrows[a] if r['v']==5]),
             tally(allrows[a]),sum(all(r['success'] for r in x if r['key']==k) for k in cases))
    section('多轮成本','组','平均用户轮数','平均模型回复数含复核','平均 tokens','对话耗时中位秒','触发复核任务','复核调用','采纳替换次数','复核异常','完全相同问题重复')
    for a,x in g.items():
        line(a,*(f'{statistics.mean(r[k] for r in x):.2f}' for k in ('turns','calls','tokens')),
             round(statistics.median(r['elapsed'] for r in x),2),sum(r['reviews']>0 for r in x),
             *(sum(r[k] for r in x) for k in ('reviews','interventions','review_errors','repeated')))
    lines.extend(['','调用数只计有记录的模型决策与复核，tokens 来自 API usage。并发与限流不同，初次对话耗时不能直接用于延迟排名。'])
    section('限流及补测','组','首次请求异常次数含自动重试','中断或缺复核数','另档重跑数','仍中断','首次多轮','首次完整指令','首次总达标')
    for a,x in allrows.items():
        line(a,sum(r['transport'] for r in x),sum(r['limited'] for r in x),sum(r['archive']!=a for r in x),
             sum(r['outstanding'] for r in x),tally(g[a],'original'),tally([r for r in x if r['v']==5],'original'),tally(x,'original'))
    lines.extend(['','只对耗尽限流重试的对话或复核另档重跑整例一次，主表固定使用补测记录，原始结果保留。'])
    section('多轮配对变化','比较','转成功','转失败','均成功','均失败','净变化百分点','场景重采样 95% 区间')
    for a,b in ('HI','IJ','JK','KL','LM','LN','MN','HL','HM','HN'):
        if a in arms and b in arms:
            line(a+' → '+b,*paired(g[a],g[b]))
    lines.extend(['','区间按 62 个场景整组有放回重采样 5000 次，仅描述场景组成敏感性。没有控制模型波动和测试时段，不能单独归因。'])
    section('多轮诊断','组','曾收到诊断','其中达标','校验终止','其中已给齐','实际调用','调用但提案不符','用户达七轮')
    for a,x in g.items():
        y=[r for r in x if r['diagnosed']]
        line(a,len(y),tally(y),sum(r['rejected'] for r in x),sum(r['rejected']*r['complete'] for r in x),
             *(sum(r[k] for r in x) for k in ('invoked','false_start','hit_limit')))
    lines.extend(['','已给齐仅说明模拟用户已经提供必要信息，模型提案仍可能有误。收到诊断后达标不证明具体纠错措施的因果效果。'])
    section('多轮未达标原因','类别',*arms)
    for reason in sorted({r['reason'] for a in arms for r in g[a]}-{''}):
        line(reason,*(sum(r['reason']==reason for r in g[a]) for a in arms))
    for label,by in [('功能',lambda r:r['key'].split('-')[0]),('输入变体',lambda r:r['v']),('场景',lambda r:r['key'])]:
        section('多轮按'+label+'统计',label,*arms)
        for k in dict.fromkeys(map(by,g[arms[0]])):
            line(k,*(tally([r for r in x if by(r)==k]) for x in g.values()))
    (RUN/(title+'.md')).write_text('\n'.join(lines)+'\n',encoding='utf8')


if __name__=='__main__':
    report(sys.argv[1] if len(sys.argv)>1 else 'HIJKLMN')
