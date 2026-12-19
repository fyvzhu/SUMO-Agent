"""Post-hoc evaluator. No prompt, checker or executing process imports this module."""
from feedback_dialog import *
from clarify_execute import grade
from clarify_score import verify
from collections import Counter
import csv

def evaluate(arm, k, case, v):
    fn = f'{k}-{v}.json'
    rec = load(RUN/arm/fn)
    out = load(RUN/('run_'+arm)/fn)
    decision = rec['steps'][-1]['reply'] if rec['steps'] else {}
    required = pending_after(case,rec)
    assert rec['complete']==(not required)
    g,_ = grade(k,case,v,RUN/arm)
    why = g.get('reason','').split(':')[0]
    if out['issue'] and g['correct']:
        why = '执行或产物检查失败'
    elif g['correct'] and not verify(case,out):
        why = '结果未达标'
    if rec.get('error'):
        why = '决策处理异常'
    elif decision.get('ask'):
        why = '提问未获匹配' if required else '资料齐后仍追问'
    elif required:
        why = '未收齐即停止'
    assert why or (g['correct'] and out['invoked'] and 'metadata' in out)
    return dict(arm=arm,key=k,v=v,skill=int(g['skill']),mode=int(g['mode']),
                exact=int(g['correct']),invoked=int(out['invoked']),success=int(not why),
                reason=why,pending=' '.join(required),tool=decision.get('tool',''),
                turns=sum(not x['internal'] for x in rec['steps']),calls=len(rec['steps']),
                tokens=rec['tokens'],issue=out['issue'],diagnosis=g.get('reason','')[:160],
                questions=' / '.join(x['reply']['ask'] for x in rec['steps'] if x['reply']['ask']))

def tally(rows,field='success'):
    n=sum(x[field] for x in rows)
    return f'{n}/{len(rows)}（{n/len(rows):.1%}）' if rows else '—'

def report(partial=False):
    cases=matrix()
    data={}
    for a in ('A','B','C','D0','D'):
        data[a]={}
        for k,c in cases.items():
            for v in range(1,7):
                name=f'{k}-{v}.json'
                if partial and not all((RUN/folder/name).exists() for folder in (a,'run_'+a)):
                    continue
                data[a][k,v]=evaluate(a,k,c,v)
    def subset(a,revision=None):
        return [r for (_,v),r in data[a].items() if revision is None or v in revision]
    multi=(1,2,3,4,6)
    for a in data:
        g=subset(a,multi)
        print(a,tally(g),tally(subset(a,[5])),Counter(x['reason'] for x in g if x['reason']))
    if partial:
        return
    rows=[r for a in 'ABCD' for r in subset(a)]
    with (RUN/'trials.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    lines=['# 四组配对实验结果','',
           '每个场景的多轮列合计第 1、2、3、4、6 种输入，另列第 5 种完整指令。各组复用相同前缀。','',
           '|方案|多轮选对 Skill|多轮参数和文件就绪|多轮最终达标|前四种多轮|完整指令|全部|平均用户轮数（多轮）|平均模型调用（多轮）|平均计费前总 tokens（多轮）|',
           '|---|---|---|---|---|---|---|---|---|---|']
    for a in 'ABCD':
        g=subset(a,multi)
        means=[f'{sum(r[f] for r in g)/len(g):.2f}' for f in ('turns','calls','tokens')]
        lines.append('|'+'|'.join([a,tally(g,'skill'),tally(g,'exact'),tally(g),
                                  tally(subset(a,[1,2,3,4])),tally(subset(a,[5])),tally(subset(a)),*means])+'|')
    lines.extend(['','## 多轮配对变化','','|比较|失败变成功|成功变失败|保持成功|保持失败|',
                  '|---|---|---|---|---|'])
    for left,right in [('A','B'),('B','C'),('C','D'),('A','D'),('D0','D')]:
        pairs=Counter((r['success'],data[right][key]['success']) for key,r in data[left].items() if key[1]!=5)
        lines.append(f'|{left} → {right}|{pairs[0,1]}|{pairs[1,0]}|{pairs[1,1]}|{pairs[0,0]}|')
    lines.extend(['','D0 为 D 内部首次试执行，单列其后的纠错净效果。','',
                  '## 多轮未达标分类','','|原因|A|B|C|D|','|---|---|---|---|---|'])
    reasons={a:Counter(x['reason'] for x in subset(a,multi)) for a in 'ABCD'}
    for key in sorted(set.union(*(set(v) for v in reasons.values()))-{''}):
        lines.append('|'+key+'|'+'|'.join(str(reasons[a][key]) for a in reasons)+'|')
    lines.extend(['','## 对话过程核验','',
                  '|阶段|多轮新增模型回复|有新增回复的多轮案例|多轮成功转失败|多轮失败转成功|',
                  '|---|---|---|---|---|'])
    for base,arm,label in [('B','C','执行前反馈'),('C','D0','复核与重新决策'),('D0','D','执行异常及结果反馈')]:
        calls=changed=lost=won=0
        for key,old in data[base].items():
            k,v=key
            path=f'{k}-{v}.json'
            prev=load(RUN/base/path)
            cur=load(RUN/arm/path)
            assert cur['steps'][:len(prev['steps'])]==prev['steps']
            assert cur['tokens']>=prev['tokens']
            if v==5:
                continue
            new=data[arm][key]
            extra=new['calls']-old['calls']
            calls+=extra
            changed+=int(extra>0)
            lost+=int(old['success']>new['success'])
            won+=int(old['success']<new['success'])
        lines.append(f'|{label}|{calls}|{changed}|{lost}|{won}|')
    lines.extend(['','## D 试执行反馈明细','',
                  '|用例|首次执行问题|最终结果|','|---|---|---|'])
    for key,item in data['D0'].items():
        if item['invoked'] and item['issue']:
            final=data['D'][key]
            lines.append(f"|{key[0]} / {key[1]}|{item['issue']}|{final['reason'] or '达标'}|")
    for level,groups in [('功能',list(dict.fromkeys(k.split('-')[0] for k in cases))),
                         ('场景',list(cases)),('输入安排',list(multi))]:
        lines.extend(['','## '+level+'多轮达标数','','|'+level+'|A|B|C|D|','|---|---|---|---|---|'])
        for label in groups:
            counts=[tally([x for x in subset(a,multi) if label in (x['v'],x['key'],x['key'].split('-')[0])]) for a in 'ABCD']
            lines.append('|'+str(label)+'|'+'|'.join(counts)+'|')
    (RUN/'scores.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    (RUN/'prompt_A.txt').write_text(PROMPT2,encoding='utf8')
    (RUN/'prompt_BC.txt').write_text(ENHANCED,encoding='utf8')
    from feedback_loop import REVIEW
    (RUN/'prompt_D_review.txt').write_text(REVIEW,encoding='utf8')

if __name__=='__main__':
    report('--partial' in sys.argv)
