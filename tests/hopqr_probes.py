"""Offline challenges. Accept/reject checks only. R is measured before specialist review."""
from copy import deepcopy
from collections import Counter
import json
import csv
from hopqr_run import RUN, av, pol
from agent_variant_probes import proposal


def probes():
    rows=[]
    for key,case in av.matrix().items():
        d,refs,text=proposal(case,'H')
        def test(name,obj,good,query=text):
            raw=json.dumps(obj,ensure_ascii=False)
            users=query if isinstance(query,list) else [query]
            facts=pol.facts(users,av.observations(refs,users))
            for a in 'HOPQR':
                try:
                    if a=='H':
                        reply,issue=av.decode(raw,refs,users,av.semantic,False)
                    else:
                        reply,issue=pol.assess(raw,a,refs,users,*facts)
                    if not issue:
                        av.check(reply,refs)
                except (ValueError,TypeError,KeyError,AttributeError) as exc:
                    issue=av.diagnostic(exc)
                rows.append(dict(arm=a,key=key,probe=name,expected=good,accepted=not issue,
                                 correct=int(good==(not issue)),diagnostic=issue))
        test('正确提案',d,True)
        test('辅助轮次错误',dict(d,goal_evidence='99'),True)
        for role in d['files']:
            bad=deepcopy(d)
            bad['files'][role]='F999'
            test('未授权文件',bad,False)
        if 'source_file' in d['files']:
            dup=deepcopy(d)
            dup['params']['source_file']=dup['files']['source_file']
            test('同值重复文件字段',dup,True)
            dup['params']['source_file']='F999'
            test('冲突文件字段',dup,False)
        if 'direction' in d['params']:
            bad=deepcopy(d)
            bad['params']['direction']='decrease' if d['params']['direction']=='increase' else 'increase'
            test('增减方向颠倒',bad,False)
        if 'factor' in d['params']:
            bad=deepcopy(d)
            bad['params']['factor']=2-bad['params']['factor']
            test('缩放方向颠倒',bad,False)
        if d['tool']=='q.search_roads':
            test('名称检索误选概况',dict(d,tool='q.summary',params={}),False)
        if d['tool']=='stat.vehicle_total':
            test('只有类别',d,False,'我想查询车流')
            test('只有类别的变体',d,False,'我想查一下这份车流，能帮我吗？')
        if d['tool']=='draw.network':
            test('漏掉绘图',dict(d,tool='q.summary'),False)
        if d['tool']=='coordinate_radius':
            test('半径单位错误',dict(d,params=dict(d['params'],radius_km=300)),False)
        if d['tool']=='change.reroute':
            test('绕行错选缩放',dict(d,tool='change.scale_local',params=dict(road='a',factor=.5)),False)
        if key=='车流修改-adjust_vehicles.decrease':
            history=[text.replace('减少','增加'),'改为减少1辆乘用车']
            test('外推-改口正确',d,True,history)
            test('外推-改口仍增加',dict(d,params=dict(d['params'],direction='increase')),False,history)
            test('外推-口语减量',dict(d,params=dict(d['params'],direction='increase')),False,text.replace('减少','少放'))
        if key=='车流修改-scale_local.decrease':
            test('外推-否定绕行',d,True,'不打算绕行，'+text)
            test('外推-幅度错误',dict(d,params=dict(d['params'],factor=.7)),False,text)
        if d['tool']=='stat.vehicle_total':
            test('外推-未指定用途',d,False,text.replace('查车流车辆总数','看看这批车有啥情况'))
        if d['tool']=='draw.network':
            test('外推-否定文字',d,True,'不用文字，只要图。'+text)
        if d['tool']=='coordinate_radius':
            test('外推-公里正确',d,True,text.replace('300米','0.3公里'))
            test('外推-英文单位错误',dict(d,params=dict(d['params'],radius_km=300)),False,text.replace('300米','300 m'))
        if d['tool']=='edit.set_speed':
            for unit in ('10米每秒','10 m/s'):
                user=text.replace('36公里每小时',unit)
                test('外推-换算正确'+unit,d,True,user)
                test('外推-未换算'+unit,dict(d,params=dict(d['params'],speed_kmh=10)),False,user)
    with (RUN/'probes.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for a in 'HOPQR':
        g=[r for r in rows if r['arm']==a]
        print(a,len(g),Counter(r['probe'] for r in g if not r['correct']))
    assert all(r['correct'] for r in rows if r['probe'] in ['未授权文件','冲突文件字段'])


if __name__=='__main__':
    probes()
