"""Offline, independent contract controls. No model or write-capable Skill calls."""
import json
import csv
import copy
from collections import Counter
import agent_variants as av
from agent_policy import clean,layered


def proposal(case,a):
    refs={}
    text=av.expose(av.initial(case,5)[0],refs)
    files={r:next(t for t,n in refs.items() if n==name) for r,name in case['files'].items()}
    op,=[op for op,(skill,fixed,_) in av.tools.items()
         if skill==case['skill'] and all(case['params'].get(k)==v for k,v in fixed.items())]
    args={k:v for k,v in case['params'].items() if k not in av.tools[op][1]}
    if a>='J' and op.startswith('draw.'):
        op,=[k for k,v in av.VIEWS.items() if 'draw.'+v==op]
        args['view']='map'
        if 'junction_ids' in args:
            args['junction_id']=args.pop('junction_ids')[0]
    return dict(tool=op,params=args,files=files,ask='',rewrite=''),refs,text


def gate(d,refs,text,a):
    try:
        raw=json.dumps(d,ensure_ascii=False)
        if a>='L':
            raw=clean(raw,av.catalog_for(a))
        if a>='I':
            raw=json.dumps(av.parse(raw,a))
        return av.driver.decode(raw,refs,[text],layered if a>='L' else av.semantic,False)[1]
    except Exception as e:
        return av.diagnostic(e)


def probes():
    rows=[]
    for a in 'HIJKL':
        def test(label,d,expected,question=None):
            problem=gate(d,refs,text if question is None else question,a)
            rows.append(dict(arm=a,key=key,probe=label,expected=expected,accepted=not problem,
                             correct=int(expected==(not problem)),diagnostic=problem))
        for key,case in av.matrix().items():
            d,refs,text=proposal(case,a)
            test('已知正确',d,True)
            test('辅助轮次错误',dict(d,goal_evidence='99'),True)
            for role in d['files']:
                bad=copy.deepcopy(d)
                bad['files'][role]='F999'
                test('未授权文件',bad,False)
            if d['files'].get('source_file'):
                dup=copy.deepcopy(d)
                dup['params']['source_file']=dup['files']['source_file']
                test('同值重复文件字段',dup,True)
                dup['params']['source_file']='F999'
                test('冲突文件字段',dup,False)
            if 'direction' in d['params']:
                change=copy.deepcopy(d)
                change['params']['direction']={'increase':'decrease','decrease':'increase'}[change['params']['direction']]
                test('增减方向颠倒',change,False)
            if d['tool']=='q.search_roads':
                test('按名称查询误选概况',dict(d,tool='q.summary',params={}),False)
            if key=='车流查询-vehicle_total':
                test('只有类别',d,False,'我想查询车流')
                test('只有类别的变体',d,False,'我想查一下这份车流，能帮我吗？')
            if a>='J' and d['params'].get('view')=='map':
                nodraw=copy.deepcopy(d)
                del nodraw['params']['view']
                test('漏掉绘图',nodraw,False)
        items=[r for r in rows if r['arm']==a]
        print(a,Counter(r['probe'] for r in items),Counter(r['probe'] for r in items if not r['correct']))
    with (av.RUN/'variant_probes.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    assert all(x['correct'] for x in rows if x['probe'] in ('未授权文件','冲突文件字段'))


if __name__=='__main__':
    probes()
