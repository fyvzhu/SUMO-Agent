"""Re-score E (or --f) with the frozen evaluator and replay simulator inputs."""
from collections import Counter
import csv
import sys

from feedback_score import evaluate, tally, grade, matrix, RUN, load, initial, expose, respond_to


def replay(case, rec):
    state = dict(sent=[], v=rec['v'])
    refs = {}
    user = initial(case, rec['v'])[0]
    for step in rec['steps']:
        if not step['internal']:
            assert user and expose(user, refs) == step['user'], rec['key']
            user = None
        if step.get('asked'):
            assert step['reply']['ask'], rec['key']
            if step['issue']:
                # E1 can release a question previously held by the literal E0 quote check.
                from feedback_e_run import refined
                assert rec['recheck']=='normalized'
                users = [s['user'] for s in rec['steps'][:rec['steps'].index(step)+1] if not s['internal']]
                assert not refined(step['reply'], refs, users)
            user = respond_to(case, state, step['reply']['ask'])
    assert refs == rec['refs'] and set(state['sent']) == set(rec['sent']), rec['key']


def run(partial):
    arm = next((a for a in 'HGF' if '--'+a.lower() in sys.argv),'E')
    first_arm = 'E1' if arm == 'E' else arm+'0'
    comparisons = 'CDEFGH'.split(arm)[0]
    cases = matrix()
    with (RUN/'trials.csv').open(encoding='utf-8-sig', newline='') as f:
        old = list(csv.DictReader(f))
    for prev in comparisons[2:]:
        with (RUN/f'trials_{prev}.csv').open(encoding='utf-8-sig', newline='') as f:
            old.extend(csv.DictReader(f))
    by_arm = {a: {} for a in 'AB'+comparisons+arm}
    for row in old:
        for field in ('v', 'skill','mode','success','exact','calls','tokens','turns'):
            row[field] = int(row[field])
        by_arm[row['arm']][row['key'],row['v']] = row
    for k,c in cases.items():
        for v in range(1,7):
            name = f'{k}-{v}.json'
            if partial and not all((RUN/d/name).exists() for d in (arm,'run_'+arm)):
                continue
            rec = load(RUN/arm/name)
            assert rec['key']==k and rec['v']==v
            replay(c,rec)
            row = evaluate(arm, k,c,v)
            first = load(RUN/('run_'+first_arm)/name)
            pre = load(RUN/first_arm/name)
            row.update(model=rec['model'], internal=sum(s['internal'] for s in rec['steps']),
                       quotes=rec['steps'][-1]['reply'].get('goal_evidence','') if rec['steps'] else '',
                       sent_questions=' / '.join(s['reply']['ask'] for s in rec['steps'] if s.get('asked')),
                       recheck=rec.get('recheck',''), transport=len(rec.get('transport',[])),
                       initial_exact=int(grade(k,c,v,RUN/(arm+'0'))[0]['correct']),
                       first_error=first['issue'] if first['invoked'] else '',
                       recovered=int(row['calls']>len(pre['steps'])),
                       pre_pass=evaluate(first_arm,k,c,v)['success'],
                       prev_D=by_arm['D'][k,v]['success'])
            by_arm[arm][k,v]=row
            if not row['success']:
                print(name,row['reason'],row['pending'],row['diagnosis'],row['issue'][:65],
                      (rec['steps'][-1]['reply'].get('ask') or rec['steps'][-1]['issue'])[:80])
    def subset(arm, single=False):
        return [x for (_,v),x in by_arm[arm].items() if (v==5)==single]
    multi = subset(arm)
    rows = list(by_arm[arm].values())
    print(arm,tally(multi),tally(subset(arm,True)),Counter(x['reason'] for x in multi),
          'first errors',[(x['key'],x['v'],x['first_error']) for x in rows if x['first_error']])
    if partial:
        return
    assert len(rows)==len(cases)*6 and all(set(x)==set(by_arm[arm]) for x in by_arm.values())
    with (RUN/f'trials_{arm}.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    lines=[f'# 自主澄清 {arm} 组复测', '',
           f"模型 {rows[0]['model']}，共 {len(cases)} 种场景，每种五种多轮输入和一种完整指令。所有 {arm} 组用户消息均已逐轮回放核对。",
           f'A 至 {comparisons[-1]} 读取前次存档。'+('G 复用 F，仅重新检查辅助字段或大类拦截的提案，有需要才续问模型。' if arm=='G' else f'{arm} 独立调用模型。')+
           '沿用相同场景、用户模拟器、轮次上限、执行器和评分。配对变化包含模型波动，无法分离每项改动的贡献。',
           '达标要求目标已获知、无需继续追问、工具和归一化参数、文件角色均正确，并通过实际 Skill 执行和结果核验。'
           '使用隔离文件、模拟用户及授权，地理编码与 OSM 使用固定响应。未测试正式服务、前端及真实用户。','',
           '|方案|多轮 Skill|多轮操作|多轮参数及文件|多轮达标|完整指令|全部|平均用户轮次|平均模型调用|平均 tokens|',
           '|---|---|---|---|---|---|---|---|---|---|']
    for a in by_arm:
        group=subset(a)
        means=[f'{sum(r[f] for r in group)/len(group):.2f}' for f in ('turns','calls','tokens')]
        lines.append('|'+'|'.join([a,*[tally(group,f) for f in ('skill','mode','exact','success')],
                              tally(subset(a,True)),tally(by_arm[a].values()),*means])+'|')
    lines.extend(['','## 触发诊断与配对结果',''])
    for label,g in [('多轮',multi),('完整指令',subset(arm,True))]:
        lines.extend([f"- {label}中，{sum(bool(x['internal']) for x in g)} 条触发内部纠错，共 {sum(x['internal'] for x in g)} 次内部回复。"
                      f"传输异常 {sum(x['transport'] for x in g)} 次。{arm}0 决策匹配 {tally(g,'initial_exact')}，"
                      f"首次执行达标 {tally(g,'pre_pass')}，触发执行后修正 {sum(x['recovered'] for x in g)} 条，最终 {tally(g)}。"])
    for base in comparisons:
        pairs=Counter((by_arm[base][r['key'],r['v']]['success'],r['success']) for r in multi)
        lines.append(f'- {base} → {arm} 多轮新增成功 {pairs[0,1]}，新增失败 {pairs[1,0]}，均成功 {pairs[1,1]}，均失败 {pairs[0,0]}。')
    lines.extend(['','## D 组多轮失败去向','',f'|D 组原因|数量|{arm} 达标|仍未达标|','|---|---|---|---|'])
    for reason in dict.fromkeys(x['reason'] for x in subset('D') if x['reason']):
        g=[r for r in multi if by_arm['D'][r['key'],r['v']]['reason']==reason]
        lines.append(f"|{reason}|{len(g)}|{tally(g)}|{sum(not r['success'] for r in g)}|")
    for label,groups in [('功能',dict.fromkeys(k.split('-')[0] for k in cases)),('输入形式',[1,2,3,4,6]),('场景',cases)]:
        cols=comparisons+arm
        lines.extend(['','## '+label+'多轮达标','','|'+label+'|'+'|'.join(cols)+'|','|---'*(1+len(cols))+'|'])
        for key in groups:
            lines.append('|'+str(key)+'|'+'|'.join(tally([r for r in subset(a)
                if key in (r['key'],r['key'].split('-')[0],r['v'])]) for a in cols)+'|')
    lines.extend(['','## 未达标明细（5 为完整指令）','','|场景|输入|分类|用户尚未提供|模型最终提案或异常|','|---|---|---|---|---|'])
    for r in rows:
        if not r['success']:
            s=load(RUN/arm/f"{r['key']}-{r['v']}.json")['steps'][-1]
            desc=s['reply'].get('ask') or s['issue'] or r['diagnosis'] or r['issue']
            lines.append(f"|{r['key']}|{r['v']}|{r['reason']}|{r['pending']}|{desc.replace(chr(10),' ')}|")
    (RUN/f'scores_{arm}.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print('\n'.join(lines[:25]))


if __name__=='__main__':
    run('--partial' in sys.argv)
