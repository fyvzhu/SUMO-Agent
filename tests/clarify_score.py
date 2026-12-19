"""Verify actual SUMO outputs and write aggregate and trial-level evidence."""
from clarify_execute import *
from collections import Counter,defaultdict
import csv
def verify(c,o):
    d=o['metadata']
    a=d.get('result',{})
    s=c['skill']
    k=o['key'].split('-')[1]
    op=c['params'].get('operation')
    if s==NQ:
        return dict(summary=a.get('edge_count')==8,
            search_roads='east' in a.get('edge_ids',[]),road_details='east' in a.get('edge_ids',[]),
            search_junctions='n1' in a.get('junction_ids',[]),lane_details='east_0' in a.get('lane_ids',[]),
            connections=bool(a.get('matches')),compare=a.get('identical')==False,
            validate=a.get('sumo_load',{}).get('status')=='pass',visualize=len(a.get('edges',[]))==8)[op]
    if s==V:
        return len(a['edges'])==8 and dict(network=True,edges='east' in a['selected_edges'],
            junctions='n1' in a['selected_junctions'],connections=bool(a['connections']) and 'east' in a['selected_edges'],
            diff=bool(a.get('changes')) and len(a.get('before',{}).get('edges',[]))==48)[op]
    if s==TQ:
        chart,txt=dict(vehicle_total=('heatmap','4 辆'),vehicle_types=('donut','3 辆'),od_distribution=('od','2 组'),
                        time_distribution=('bars','900 秒'),edge_usage=('edge','2 辆'),vehicle_route=('route','x → a → b → y'),
                        turn_ratio=('turns','3 车次'))[op]
        return d['chart']['kind']==chart and txt in d['text']
    v=d['validation']
    if d['status']!='SUCCESS':return False
    if s in (S,R,NE):
        if v['sumo_load']['status']!='pass':return False
        xml=ET.parse(o['artifacts']['network'])
        edges={e.get('id'):e for e in xml.findall('edge') if not e.get('function')}
        if s==S:return len(edges)==48 and all(len(e.findall('lane'))==1 for e in edges.values())
        if s==R:return d['parameters']['area_mode']==k and len(edges)>0
        if op=='set_speed':return float(xml.find('.//lane[@id="east_0"]').get('speed'))==10
        if op=='set_permissions':return set(xml.find('.//lane[@id="east_0"]').get('allow').split())=={'bus','bicycle'}
        if op=='set_lane_count':return len(edges['east'].findall('lane'))==1
        if op=='set_oneway':return 'east' in edges and 'east_reverse' not in edges
        if op=='delete_edges':return 'east' not in edges
        if op=='crop':return set(edges)==set(c['params']['crop_edge_ids'])
        if op=='add_edge':return {'new_road','-new_road'}<=set(edges)
        if op=='set_connections':
            z=c['params']['connections'][0]
            return not any((e.get('from'),e.get('to'),e.get('fromLane'),e.get('toLane'))==('east',z['to_edge'],str(z['from_lane']),str(z['to_lane'])) for e in xml.findall('connection'))
        return False
    xml=ET.parse(o['artifacts']['routes'])
    vs=xml.findall('vehicle')
    shared={z.get('id'):z.get('edges').split() for z in xml.findall('route')}
    def path(z):
        if z.get('route'):return shared[z.get('route')]
        return z.find('route').get('edges').split()
    if not d['validated'] or v['sumo_load']!='pass' or len(vs)!=d['vehicle_count'] or not vs:return False
    if s==TE:
        count=dict(adjust_vehicles=(3,5),adjust_od=(3,5),scale_global=(2,6),scale_local=(3,5),
                   redistribute_vehicle_mix=(4,4),reroute=(4,4))[op][k.endswith('increase')]
        if len(vs)!=count:return False
        if op=='redistribute_vehicle_mix':return d['edit_result']['after_mix']=={'passenger':2,'bus':2}
        if op=='reroute':return d['edit_result']['changed_count']==1 and sum('a' in path(z) for z in vs)==1
        if op=='adjust_od':
            return sum((path(z)[0],path(z)[-1])==('x','y') for z in vs)==count-1
        return d['edit_result']['changed_count']==abs(count-4)
    if k.startswith('random.'):
        if 'traffic_level' in c['params']:return v['target_met'] and v['achieved_level']==c['params']['traffic_level']
        return v['expected_vehicles']==8
    if k in ('od_pair.number','od_pair.rate'):
        p=c['params']
        for z in vs:
            route=path(z)
            if route[0]!=p['origin'] or route[-1]!=p['destination'] or not set(p.get('via_edge_ids',[]))<=set(route):return False
    return len(vs)=={'od_pair.csv':7,'geo_od':4,'taz_od':4,'gps':1,'detector.dfrouter':7}.get(k,5)

def score(kind,k,c,v):
    name=f'{k}-{v}.json'
    retry=RUN/(kind+'_utf8')/name
    o=load(retry if retry.exists() else RUN/kind/name)
    err=o.get('reason','')
    ok=False
    if 'metadata' in o:
        try:ok=verify(c,o)
        except Exception as e:err='核验异常 '+repr(e)
        if not ok and not err:err='结果不符'
    if 'failure' in o:err='执行失败 '+o['failure'][-140:]
    rec={} if kind=='controls' else load(RUN/('dialogues' if kind=='baseline' else 'cards' if kind=='split' else kind+'_input')/name)
    replies=[t['reply'] for t in rec.get('steps',[])]
    last=replies[-1] if replies else {}
    if err=='Skill' and not last.get('skill'):err='未选Skill'
    return dict(arm=kind,key=k,v=v,skill=int(o.get('skill',False)),mode=int(o.get('mode',False)),
                ready=int(o.get('ready',False)),params=int(o.get('correct',False)),executed=int('metadata' in o),
                success=int(ok),reason=err.replace('\n',' '),retry=int(retry.exists()),turns=len(replies),tokens=rec.get('tokens',0),
                goal=c['skill'],selected=last.get('skill',''),asks=' | '.join(str(t.get('ask','')) for t in replies))
def report(arms):
    cases=matrix()
    rows=[score(arm,k,c,v) for arm in arms for k,c in cases.items() for v in range(1,6)]
    with (RUN/'trials.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    text=['# 自然语言澄清测试','', '每种方式5个场景。baseline 为注册目录加参数提示，split 为相同实现按操作列出工具。adaptive 复用 split 对话前缀，按追问逐项提供文件，分歧处重新调用模型。controls 直接传入标准参数。详见 README.md。','']
    for arm in arms:
        g=[r for r in rows if r['arm']==arm]
        print(arm,{x:sum(r[x] for r in g) for x in ['skill','mode','ready','params','executed','success','turns','tokens']})
        print(Counter(r['reason'].split(':')[0] for r in g if r['reason']))
        text.extend([f'## {arm}', '', '|分类|次数|选对技能|选对分支|参数及文件正确且就绪|结果达标|准确率|','|---|---:|---:|---:|---:|---:|---:|'])
        groups=['全部',*dict.fromkeys(k.split('-')[0] for k in cases),*['对话'+str(i) for i in range(1,6)],*cases]
        for label in groups:
            z=[r for r in g if label in ('全部',r['key'].split('-')[0],r['key'],'对话'+str(r['v']))]
            vals=[sum(r[x] for r in z) for x in ('skill','mode','params','success')]
            if arm=='controls':vals[:3]=['—']*3
            line='|'+'|'.join(map(str,[label,len(z),*vals,f'{vals[-1]/len(z):.1%}']))+'|'
            text.append(line)
            if label not in cases:print(line)
        text.append('')
    (RUN/'scores.md').write_text('\n'.join(text),encoding='utf8')
if __name__=='__main__':report(sys.argv[1:] or ['baseline','split','adaptive','controls'])
