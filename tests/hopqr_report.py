"""Score outcomes after the run. No expected answers are used to repair proposals."""
import csv
import statistics
from collections import Counter
from hopqr_run import RUN, av, label
from hopqr_extra import variants
from agent_variant_report import trial, paired, tally
from clarify_execute import normalized
from clarify_score import verify


def audit(a,extra,k,c,v):
    r=trial(label(a,extra),k,c,v)
    r.update(arm=a,extra=int(extra),equivalent=0,verified=0)
    fn=f'{k}-{v}.json'
    rec=av.load(RUN/r['archive']/fn)
    out=av.load(RUN/('run_'+r['archive'])/fn)
    if rec['steps']:
        d=rec['steps'][-1]['reply']
        s=c['skill']
        if s==d.get('skill') and not d.get('ask'):
            try:
                files={role:rec['refs'][token] for role,token in d['files'].items()}
                if files==c['files']:
                    r['equivalent']=int(normalized(s,av.bind(s,d['params'],files))==
                                        normalized(s,av.bind(s,c['params'],files)))
            except (KeyError,TypeError,ValueError):
                pass
    if r['equivalent'] and out['invoked'] and not out['issue'] and 'metadata' in out:
        r['verified']=int(bool(verify(c,out)))
    assert r['success']<=r['verified']
    return r


def write(name,rows):
    with (RUN/name).open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    lines=['# H 与 O–R 配对评测','',
           '使用 qwen3.5-plus API，五组交错运行。H 使用原始提示及宽松辅助字段检查，归档名 Href。'
           'O 在 H 上区分查询、绘图和附图。P 加入文件及数值事实，Q 增加语义检查与格式归一，R 在特定冲突下增加复核。','',
           '同一方式的五个多轮变体与一次完整指令分开计分。模拟用户按规则回答，最多七轮。主指标要求需求收齐、参数与文件匹配、真实 Skill 调用并通过结果检查。'
           '地理编码和 OSM 下载使用固定响应。使用临时目录直接执行，不覆盖 UI、数据库、真实用户确认及公网下载。'
           '附图单独离线验证，不提高主指标。外推样例由人工改写，共用部分素材，不代表线上随机样本。','']
    rows=[]
    for extra in [False,True]:
        cases=variants(av.matrix()) if extra else av.matrix()
        by={}
        groups={}
        lines+=['## '+('补充改写' if extra else '主测试'),'',
                '|组|多轮成功|完整指令成功|多轮实际调用|多轮提案等效且结果达标¹|平均用户轮次|平均模型调用|平均 token|复核/改判|',
                '|---|---|---|---|---|---|---|---|---|']
        for a in 'HOPQR':
            g=[audit(a,extra,k,c,v) for k,c in cases.items() for v in range(1,7)]
            rows.extend(g)
            by[a]=m=[r for r in g if r['v']!=5]
            groups[a]=[r for r in g if r['v']==5]
            avg=lambda f:f"{statistics.mean(r[f] for r in m):.2f}"
            count=lambda f:sum(r[f] for r in m)
            lines.append('|'+ '|'.join([a,tally(m),tally(groups[a]),tally(m,'invoked'),tally(m,'verified'),
                         avg('turns'),avg('calls'),avg('tokens'),f"{count('reviews')}/{count('interventions')}"])+'|')
            print(extra,lines[-1],flush=True)
        lines+=['','¹ 仅用于检查评测口径差异。即使碰巧猜对，也不把缺少明确需求的调用算作成功。','',
                '|配对|新增成功|退步|均成功|均失败|差值（百分点）|按场景重采样 95% 区间|',
                '|---|---|---|---|---|---|---|']
        for pair in ['HO','OP','PQ','QR','HQ','HR']:
            lines.append('|'+pair+'|'+'|'.join(map(str,paired(by[pair[0]],by[pair[1]])))+'|')
        lines+=['','### 多轮未通过原因','']
        for a,m in by.items():
            failures=Counter(r['reason'] for r in m if not r['success'])
            lines.append('- '+a+'　'+'，'.join(f'{k} {n}' for k,n in failures.items()))
        lines+=['','### 各方式的多轮成功次数（每组 5 次）','','|方式|H|O|P|Q|R|','|---|---|---|---|---|---|']
        for k in cases:
            lines.append('|'+k+'|'+'|'.join(str(sum(r['success'] for r in m if r['key']==k)) for m in by.values())+'|')
        lines.append('')
    write('trials.csv',rows)
    write('failures.csv',[r for r in rows if not r['success']])
    (RUN/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(len(rows),'limited',sum(r['limited'] for r in rows),'unresolved',sum(r['outstanding'] for r in rows))


if __name__=='__main__':
    main()
