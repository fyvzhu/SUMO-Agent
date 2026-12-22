"""Offline audit of live_branch_matrix evidence. No provider/DB access."""
from pathlib import Path
from html import escape
import csv
from hashlib import sha256
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from statistics import median

base=Path(__file__).resolve().parent/'results'/'branch-matrix'
groups={'ng':'路网下载及生成','nq':'路网查询','ne':'路网修改','tg':'车流生成','tq':'车流查询','te':'车流修改'}
labels = {
'ng':'simplified 简化网格 bbox 边界框 place_area 地名 coordinate_radius 中心与半径 polygon 多边形 od_extent OD范围 taz_extent 交通分区',
'nq':'summary 概况 search_roads 搜索道路 road_details 道路详情 search_junctions 搜索路口 lane_details 车道详情 connections 连接关系 compare 对比 validate 校验 visualize 可视化',
'ne':'set_speed 限速 delete_edges 删除道路 set_lane_count 车道数 set_permissions 通行权限 set_oneway 单行道 set_connections 车道连接 crop 裁剪 add_edge 新增道路',
'tg':'random 随机 od_pair 指定起终点 geo_od 经纬度OD taz_od 分区矩阵 turn_ratio 转向比例 detector 检测器 gps GPS轨迹',
'tq':'vehicle_total 车辆总数 vehicle_types 车型 time_distribution 时间分布 od_distribution OD分布 edge_usage 道路车流 vehicle_route 车辆路线 turn_ratio 转向比例',
'te':'adjust_vehicles 增减车辆 adjust_od 指定OD增减 scale_global 整体缩放 scale_local 局部缩放 redistribute_vehicle_mix 车型比例 reroute 绕行'}
modes={'full':'完整参数','multi':'多轮澄清','resume':'挂起与恢复','cancel':'取消'}
names={}
for group,line in labels.items():
    pairs=iter(line.split())
    for op,label in zip(pairs,pairs):
        names[group+'-'+op]=label
assert len(names)==44
batches=['core','gen','retry','again','pick','pick2','extra','network','last','verify']
success='通过'
def raw(calls):
    return [x for c in calls for x in [c['text']]+[t['args'].get('markdown','') for t in c['tools']] if x]

def inspect_file(path,g,op,t):
    p=t['job']['parameters']
    root=ET.parse(path).getroot()
    edges={e.get('id'):e for e in root.findall('edge') if not e.get('function')}
    lanes={e.get('id'):e for e in root.findall('edge/lane')}
    if g=='ng':
        if op=='simplified':
            return len(edges)==48 and p.get('nx')==p.get('ny')==p.get('lanes')==3 and p.get('road_length_m')==300 and all(len(e.findall('lane'))==3 for e in edges.values())
        if p.get('area_mode')!=op or not edges:return False
        if op=='place_area':return p.get('location')=='广州大学城'
        if op=='coordinate_radius':return (p.get('center_lon'),p.get('center_lat'),p.get('radius_km'))==(116.402,39.902,.4)
        box=p.get('bbox') or []
        if op=='od_extent':return len(box)==4 and box[0]<=116.399 and box[1]<=39.899 and box[2]>=116.405 and box[3]>=39.905
        return box==[116.399,39.899,116.405,39.905]
    if g=='ne':
        if p.get('operation')!=op:return False
        if op=='set_speed':return all(abs(3.6*float(l.get('speed'))-30)<.1 for l in edges['east'].findall('lane'))
        if op=='delete_edges':return len(edges)==7 and 'east' not in edges
        if op=='set_lane_count':return len(edges['east'].findall('lane'))==1
        if op=='set_permissions':return 'truck' in lanes['east_0'].get('disallow','') and 'truck' not in lanes['east_1'].get('disallow','')
        if op=='set_oneway':return 'east' in edges and 'east_reverse' not in edges
        if op=='set_connections':return not root.findall("connection[@from='east'][@to='north'][@fromLane='0'][@toLane='0']")
        if op=='crop':return set(edges)=={'east','north','west','south'}
        if op=='add_edge':return 'diagonal' in edges and '-diagonal' in edges and edges['diagonal'].get('from')=='n0' and edges['diagonal'].get('to')=='n2'
    vehicles=root.findall('vehicle')
    routes=[v.find('route').get('edges').split() for v in vehicles]
    if len(vehicles)!={'adjust_vehicles':9,'adjust_od':15,'scale_global':24,'scale_local':24,'redistribute_vehicle_mix':12,'reroute':12,
                        'random':8,'od_pair':5,'geo_od':4,'taz_od':4,'turn_ratio':5,'detector':5,'gps':1}[op]:return False
    if g=='te':
        if p.get('operation')!=op:return False
        if op=='adjust_od':return p.get('origin')=='A0A1' and p.get('destination')=='B2C2' and all(r[0]=='A0A1' and r[-1]=='B2C2' for r in routes)
        if op=='reroute':return sum('A1B1' not in r for r in routes)==6
        if op=='scale_local':return p.get('road')=='A1B1' and all('A1B1' in r for r in routes)
        if op=='redistribute_vehicle_mix':
            types={v.get('id'):v.get('vClass') for v in root.findall('vType')}
            return sum(types.get(v.get('type'))=='truck' for v in vehicles)==3
        return True
    if p.get('method')!=op or not all(r for r in routes):return False
    if op=='od_pair':return all(r[0]==p['origin']=='bottom0A0' and r[-1]==p['destination']=='A0bottom0' for r in routes)
    return True

def query_ok(op,query,t):
    result=query['result']
    text=result.get('result') or ''
    ui=t.get('replyUI','')
    if not text or not ui:return False
    if result.get('chart') and 'chart' not in t['replyMedia']:return False
    if op=='visualize':return result.get('map') and 'visualization' in t['replyMedia']
    if op=='connections':
        links=json.loads(text).get('matches',[])
        return bool(links) and all(':n1_' in item.get('via','') for item in links)
    if op=='summary':return json.loads(text).get('edge_count')==8 and '8' in ui
    if op=='validate':return 'status' in json.loads(text)
    if op=='compare':return json.loads(text).get('identical') is False and '48' in ui
    checks={'search_roads':['人民路-east'],'road_details':['east','50'],'lane_details':['east_0'],'search_junctions':['n1'],
        'vehicle_total':['12'],'vehicle_types':['12'],'time_distribution':['30','6'],'od_distribution':['A0A1','B2C2','12'],
        'vehicle_route':['car0','A0A1','B2C2'],'turn_ratio':['A1','12'],'edge_usage':['A1B1','12']}
    return all(s.lower() in text.lower() and s.lower() in ui.lower() for s in checks[op])


def campus_file(path,g,op,t):
    p=t['job']['parameters']
    x=ET.parse(path)
    if g in ('ne','te'):
        if p.get('source_sha256')!=sha256((base/'gen/ng-place_area-full.net.xml').read_bytes()).hexdigest():return False
        if g=='te' and p.get('demand_sha256')!=sha256((base/'campSeed/tg-random-full.rou.xml').read_bytes()).hexdigest():return False
    if g=='ne':
        ids={e.get('id') for e in x.findall('edge') if not e.get('function')}
        lanes=x.findall("edge[@id='1322773462#0']/lane")
        if p.get('operation')!=op:return False
        if op=='set_speed':return len(lanes)==2 and all(abs(3.6*float(l.get('speed'))-30)<.1 for l in lanes)
        if op=='delete_edges':return len(ids)==1969 and '1330333100#1' not in ids and '-1330333100#1' in ids
        if op=='set_lane_count':return len(lanes)==1
        if op=='set_permissions':return len(lanes)==2 and 'truck' in lanes[0].get('disallow','').split() and 'truck' not in lanes[1].get('disallow','').split()
        if op=='set_oneway':return '1330333100#1' in ids and '-1330333100#1' not in ids and len(ids)==1969
        if op=='set_connections':return [(e.get('fromLane'),e.get('toLane')) for e in x.findall("connection[@from='1322773462#0'][@to='1322773462#1']")]==[('1','1')]
        if op=='crop':return ids=={f'{sign}1330333100#{i}' for i in range(3) for sign in ['','-']}
        if op=='add_edge':
            e=x.find("edge[@id='campus_shortcut']")
            return len(ids)==1971 and e is not None and e.get('from')=='1332071858' and e.get('to')=='2245967715' and len(e.findall('lane'))==1 and abs(float(e.find('lane').get('speed'))*3.6-30)<.1
    cars=x.findall('vehicle')
    routes=[v.find('route').get('edges').split() for v in cars]
    if g=='tg':return len(cars)==581 and p.get('method')=='random'
    if p.get('operation')!=op:return False
    count=sum('1459193570#5' in row for row in routes)
    if op=='adjust_vehicles':return len(cars)==561
    if op=='adjust_od':
        return len(cars)==586 and sum(row[0]=='1381978080#0' and row[-1]=='1395657834#2' for row in routes)==16
    if op=='scale_global':return len(cars)==1162 and count==256
    if op=='scale_local':return len(cars)==709 and count==256 and p.get('road')=='1459193570#5'
    if op=='reroute':return len(cars)==581 and count==64
    if op=='redistribute_vehicle_mix':
        types={v.get('id'):v.get('vClass') for v in x.findall('vType')}
        return len(cars)==581 and sum(types.get(v.get('type'))=='truck' for v in cars)==116
    return False

def campus_query(op,query,t):
    result=query['result']
    text=result.get('result') or ''
    ui=t.get('replyUI','').replace(',','').replace('，','')
    if not text or not ui:return False
    if result.get('chart') and 'chart' not in t['replyMedia']:return False
    if op=='visualize':return result.get('map') and 'visualization' in t['replyMedia']
    if op=='validate':return 'status' in json.loads(text) and '连通' in ui
    if op=='connections':
        links=json.loads(text).get('matches',[])
        return len(links)==2 and all(':12684994583_' in item.get('via','') for item in links) and '1322773462#0' in ui and '1322773462#1' in ui
    if op=='search_roads':
        ids={f'1386921470#{i}' for i in range(4)}
        return set(json.loads(text).get('edge_ids',[]))==ids and all(x in ui for x in ids)
    if op=='search_junctions':
        return '12684994583' in text and '12684994583' in ui and any(s in ui for s in ['信号灯','traffic_light','1322773462'])
    if op=='compare':return '1330333100#1' in text and '1330333100#1' in ui and ('1969' in ui or '1 条' in ui)
    if op=='road_details':return '1322773462#0' in text and '2' in ui and any(s in ui for s in ('39.99','40','11.11'))
    if op=='lane_details':return '1322773462#0_0' in text and '398' in ui and any(s in ui for s in ('39.99','40','11.11'))
    if op=='od_distribution':return '160' in text and any(s in ui for s in ('-1487601255','1381978080#0')) and '11' in ui
    checks={'summary':['1970','1362'],'search_roads':[f'1386921470#{i}' for i in range(4)],
        'vehicle_total':['581'],'vehicle_types':['581'],'time_distribution':['101','98','87','83','114','600'],
        'vehicle_route':['-1424577658#4','-1424577658#3','-1424577658#2','-1424577658#1','-1489070856'],
        'turn_ratio':['69','59'],'edge_usage':['128','1459193570#5']}
    return all(s in text and s in ui for s in checks[op])

def evaluate(r,folder):
    campus=folder.startswith('camp')
    verify_query=campus_query if campus else query_ok
    verify_file=campus_file if campus else inspect_file
    g,op,mode=r['key'].split('-')
    ts=r['turns']
    if r.get('exception'):return ['采集超时或异常']
    if not ts:return ['未发出']
    errors=[]
    actions=[a for a in r['actions'] if 'error' not in a]
    for i,t in enumerate(ts,1):
        raw_strings=raw([c for c in r['calls'] if c['turn']==i])
        for prefix in ('reply','result') if 'result' in t else ('reply',):
            body=t.get(prefix+'Body')
            if prefix=='reply' and re.search(r'!\[.*?\]\(.*?\.png\)',t.get('replyUI','')):errors.append('界面显示无效图片标记')
            if t.get('nativeReady') is False:errors.append('测试服务未注册预览接口' if folder=='campRetry3' else '实时视图未加载')
            if not body:errors.append('模型未正常回复')
            elif body not in raw_strings:errors.append('原文待复核')
            if not t.get(prefix+'UI') or not (base/folder/t[prefix]).is_file():errors.append('缺少界面证据')
    if r['errors']:errors.append('页面异常')
    first=ts[0].get('task',{})
    if mode in ('cancel','resume'):
        pos=next(i for i,t in enumerate(ts) if t['input'].startswith(('请取消','先挂起')))
        first=ts[pos-1]['task']
        if first.get('op')!=op:errors.append('切换前未锁定目标分支' if mode=='resume' else '仅取消大类或未建任务')
    ident=first.get('id')
    last=ts[-1]
    if mode=='cancel':
        if not any(a['name']=='cancel_task' and ident and a['before'].get('id')==ident for a in actions) or last['task'] or last['paused'] or any('job' in a or a.get('name')=='run_query' for a in actions):
            errors.append('取消未证实')
        return list(dict.fromkeys(errors))
    if mode=='resume':
        secondary='vehicle_total' if g=='nq' else 'summary'
        qs=[a for a in actions if a['name']=='run_query' and a['result'].get('tool')==secondary and a['before'].get('id')!=ident and verify_query(secondary,a,ts[a['turn']-1])]
        if not qs:errors.append('插入查询未证实')
        if not any(p['id']==ident for t in ts[pos:] for p in t['paused']):errors.append('无原任务挂起快照')
        if not any(a['name']=='resume_task' and a['after'].get('id')==ident and (not qs or a['turn']>qs[0]['turn']) for a in actions) or any(p['id']==ident for p in last['paused']):errors.append('未恢复原ID')
    if mode=='full' and g in ('nq','tq') and len(ts)>1:errors.append('首轮未执行查询')
    if mode=='multi' and (not ident or len(ts)<2):errors.append('未建立澄清状态')
    if g in ('nq','tq'):
        targets=[a for a in actions if a['name']=='run_query' and a['result'].get('tool')==op and a['before'].get('op')==op]
        if not targets:errors.append('目标查询未执行')
        elif not verify_query(op,targets[-1],ts[targets[-1]['turn']-1]):errors.append('查询范围或结果不符')
    else:
        targets=[a for a in actions if a.get('job') and a['before'].get('op')==op]
        if mode=='full' and (first.get('status')!='waiting_approval' or r.get('repair')):errors.append('首轮未进入确认')
        if not targets:errors.append('未提交目标作业')
        elif last.get('job',{}).get('status')!='SUCCESS':
            errors.append('下载服务失败' if 'download' in str(last.get('job',{}).get('error')) else '未取到成功终态')
        elif last['input']!='确认' or ts[-2]['task'].get('status')!='waiting_approval':errors.append('缺少有效授权')
        elif not last.get('resultBody') or not last.get('artifact'):errors.append('缺终态或产物')
        elif sha256((base/folder/last['artifact']['file']).read_bytes()).hexdigest()!=last['artifact']['sha']:errors.append('产物摘要不一致')
        elif not verify_file(base/folder/last['artifact']['file'],g,op,last):
            errors.append({'random':'泊松抽样未满足指定辆数','set_permissions':'权限扩大至整条道路'}.get(op,'产物与要求不符'))
    if targets and mode in ('multi','resume') and targets[-1]['before'].get('id')!=ident:errors.append('目标任务ID改变')
    return list(dict.fromkeys(errors))

def load(folders=batches):
    attempts=defaultdict(list)
    for folder in folders:
        for p in sorted((base/folder).glob('*.json')):
            if not p.stat().st_size:continue
            r=json.loads(p.read_text(encoding='utf8'))
            if not r.get('ended'):continue
            reasons=evaluate(r,folder)
            attempts[r['key']].append((folder,r,reasons))
    return attempts

def main_row(options):
    return next((x for x in options if not x[1].get('exception')),options[0])

pagehead="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SUMO Agent 对话实测</title><style>
body{font:16px/1.65 system-ui,'Microsoft YaHei',sans-serif;background:#f4f7fa;color:#132d44;max-width:1200px;margin:auto;padding:24px}
h1{margin-bottom:4px;font-size:29px}h2{font-size:22px}small,code{color:#536679;display:block}a{color:#036480;text-decoration:none}a:hover{text-decoration:underline}
table{width:100%;border-collapse:collapse;background:white}td,th{border:1px solid #dbe4e9;padding:9px;text-align:left}
th{background:#16354b;color:white;position:sticky;top:0}td:first-child{width:24%}td{width:19%;vertical-align:top}
.good,.bad,.partial{display:block;font-weight:600}.good{color:#007153}.bad{color:#ab303d}.partial{color:#9d5000}
pre{font:14px/1.65 Consolas,'Microsoft YaHei',monospace;white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f9;padding:13px}
section,article{padding:15px 23px;border:1px solid #d8e3eb;background:white;border-radius:10px;margin:15px 0}summary{cursor:pointer;color:#006a7f}
img{width:100%;height:auto}strong{color:#055f57}nav a{margin-right:12px}details{margin:10px 0}
@media(max-width:760px){body{padding:7px;font-size:13px}td,th{padding:4px;overflow-wrap:anywhere}table{table-layout:fixed}section,article{padding:8px}}
</style><body>"""
def accordion(title,content):
    return '<details><summary>'+escape(title)+'</summary>'+content+'</details>'

def code(text):
    if not isinstance(text,str):text=json.dumps(text,ensure_ascii=False,indent=2)
    return '<pre>'+escape(text)+'</pre>'

def tag(issues):
    if not issues:return 'good','通过'
    if issues==['首轮未进入确认'] or issues==['首轮未执行查询']:return 'partial','补答完成'
    if issues==['仅取消大类或未建任务']:return 'partial','仅取消大类'
    return 'bad','未通过'

def detail(key,attempts,campus,*,question=None,report=None):
    prefix='campus' if campus else 'matrix'
    g,op,mode=key.split('-')
    if question:
        prefix='questions'
    title=question or ' · '.join([groups[g],names[g+'-'+op],modes[mode]])
    file=(report+'-' if report else '')+prefix+'-'+key+'.html'
    anchor = prefix+'-'+key if report else g+'-'+op
    html=pagehead+f'<a href="../{report or prefix}.html#{anchor}">← 返回矩阵</a><h1>{escape(title)}</h1><code>{key}</code>'
    html+='<nav>'+''.join(f'<a href="#{folder}">{folder}</a>' for folder,_,_ in attempts)+'</nav>'
    if campus and g=='tg':html=html.replace('campus.html#tg-random','index.html').replace('返回矩阵','返回总览')
    for folder,r,errs in attempts:
        css,verdict=tag(errs)
        html+=f'<h2 id="{folder}">{folder} · {verdict}</h2><span class="{css}">'+'，'.join(errs)+'</span>'
        html+=f'<a href="../{folder}/{key}.json">完整 JSON 记录</a> · {len(r["calls"])} 次模型返回 · {len(r["turns"])} 轮输入'
        if r.get('exception'):html+=code(r['exception'])
        if r.get('error'):html+=f'<a href="../{folder}/{r["error"]}">异常截图</a>'
        for i,t in enumerate(r['turns'],1):
            html+=f'<article><strong>用户 · 第 {i} 轮</strong>'+code(t['input'])+'<small>'+escape('、'.join(t['files']))+'</small>'
            for label in ['reply','result']:
                if label+'UI' not in t:continue
                title='聊天正文' if label=='reply' else '作业终态通知'
                html+='<h3>'+title+'</h3>'+code(t[label+'Body'] or t[label+'UI'])
                html+=accordion('展开浏览器中的可见文字',code(t[label+'UI']))
                html+=accordion('展开前端处理记录和媒体类型',code([t.get(label+'Trace'),t.get(label+'Media')]))
            for phase,caption in [('pending','发送中'),('reply','回复'),('result','作业结果'),('native','实时视图'),('overlay','属性叠加')]:
                if phase in t:
                    link='../'+folder+'/'+t[phase]
                    html+=accordion(caption+'截图',f'<a href="{link}"><img loading="lazy" src="{link}" alt="{caption}"></a>')
            html+=accordion('模型公开原文与工具调用（按返回顺序）',code([c for c in r['calls'] if c['turn']==i]))
            html+=accordion('任务快照、挂起栈和工具执行结果',code([t.get('task'),t.get('paused')]+[a for a in r['actions'] if a['turn']==i]))
            if t.get('job'):
                html+=accordion('实际提交参数及作业状态',code(t['job']))
            if 'artifact'in t:
                art=t['artifact']
                html+=f'<a href="../{folder}/{art["file"]}">实际产物 {art["file"]}</a>'+code(art)
            html+='</article>'
    (base/'cases'/file).write_text(html+'</body></html>',encoding='utf8')
    return 'cases/'+file

def render(data,campus=False):
    prefix='campus' if campus else 'matrix'
    expected={k+'-'+m for k in names if not campus or k[:2] not in ('tg','ng') for m in modes}
    selected={k:main_row(v) for k,v in data.items() if k in expected}
    if expected-set(selected):raise ValueError('Missing evidence: '+str(expected-set(selected)))
    main=[row for _,row,_ in selected.values()]
    calls=[c for r in main for c in r['calls']]
    turns=[t for r in main for t in r['turns']]
    latencies=[t['replyTrace']['elapsed_ms'] for t in turns if t.get('replyTrace')]
    images=sum(bool(t.get(label)) for t in turns for label in ['pending','reply','result'])
    matches=total=0
    for r in main:
        for i,t in enumerate(r['turns'],1):
            for prefix_ in ('reply','result'):
                if t.get(prefix_+'Body'):
                    total+=1
                    matches+=t[prefix_+'Body'] in raw([c for c in r['calls'] if c['turn']==i])
    html=pagehead+'<nav><a href="index.html">实测总览</a><a href="campus.html">广州大学城</a><a href="matrix.html">原始全分支测试</a></nav>'
    html+='<h1>'+('广州大学城 · 真实路网与仿真车流' if campus else '六类业务 · 原始全分支测试')+'</h1>'
    html+=f'<p>选取 {len(main)} 个主样本，共 {len(turns)} 轮输入，{len(calls)} 次模型返回，{images} 张截图。{matches}/{total} 条非空正文与模型文本或选项工具的 Markdown 逐字一致。'
    if latencies:html+=f'处理记录中位耗时 {median(latencies)/1000:.1f} 秒。'
    html+='每格可点击查看全部尝试。<a href="'+prefix+'.csv">导出明细</a></p>'
    html+='<section>以每格第一条无采集异常的记录计分。浏览器超时另行保留，业务失败、模型不可用、外部服务失败均不抹掉。复测单列在主结果下方。<br>通过要求模型有公开答复、界面有正文、操作及结果符合检查点。完整参数的写入任务还须直接进入确认，补答后完成单列。取消检查提交前的任务。挂起检查分支、插入查询、同一 ID 恢复和最终结果。<br>原始测试中有些切换发生在大类选定后、具体操作选定前，这些记录无法验证具体分支，另附进入分支后的复测。每个场景独立会话。多轮用例补充参数和附件，遇到菜单可选编号，写入可再补一次。对话轮数有限，未通过只代表本次未达到检查点。</section>'
    results=[]
    totals=Counter()
    (base/'cases').mkdir(exist_ok=True)
    for group in groups:
        keys=[k for k in names if k.startswith(group) and k+'-full' in expected]
        if not keys:continue
        html+='<h2>'+groups[group]+'</h2><table><thead><tr><th>分支</th>'+''.join('<th>'+v+'</th>' for v in modes.values())+'</tr></thead><tbody>'
        for key in keys:
            html+=f'<tr id="{key}"><td>{names[key]}<code>{key[3:]}</code></td>'
            for mode in modes:
                k=key+'-'+mode
                if k not in selected:
                    html+='<td>待采集</td>';continue
                link=detail(k,data[k],campus)
                f,r,err=selected[k]
                css,label=tag(err)
                totals[group,mode]+=int(not err)
                html+=f'<td><a class="{css}" href="{link}">{label} ↗</a><small>'+('，'.join(err) if err else f'{len(r["turns"])} 轮')+'</small>'
                for ff,rr,reasons in data[k]:
                    if ff!=f:
                        text='采集异常' if rr.get('exception') else '复测 '+tag(reasons)[1]
                        html+=f'<small><a href="{link}#{ff}">{text} · {ff}</a></small>'
                    results.append([groups[group],names[key],modes[mode],k,ff,'主样本' if ff==f else '其他尝试',tag(reasons)[1],'，'.join(reasons),len(rr['turns']),len(rr['calls']),ff+'/'+k+'.json'])
                html+='</td>'
            html+='</tr>'
        counts=[totals[group,m] for m in modes]
        print(prefix,group,counts,sum(counts))
        html+='<tr><td>严格通过</td>'+''.join(f'<td>{i} / {len(keys)}</td>' for i in counts)+'</tr></tbody></table>'
    with (base/(prefix+'.csv')).open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.writer(handle)
        writer.writerow('业务 分支 场景 编号 批次 类型 结论 原因 输入轮数 模型返回数 数据'.split())
        writer.writerows(results)
    (base/(prefix+'.html')).write_text(html+'</body></html>',encoding='utf8')
    print(prefix,len(main),len(turns),len(calls),images,matches,total,Counter(c['model'] for c in calls))
    return [sum(totals[g,m]for g in groups)for m in modes]

def campus_load():
    return load(['campSeed','campEdit','campNet','campCompare','campTraffic','campRetry','campRetry2','campRetry3','campRetry4','campFollow','campCheck','campViewer'])

def build():
    original=load()
    campus=campus_load()
    first=render(original)
    second=render(campus,True)
    seed=detail('tg-random-full',campus['tg-random-full'],True)
    html=pagehead+'<h1>SUMO Agent · 真实模型与浏览器联测</h1><p>2026 年 12 月 22 日　·　Edge　·　qwen3.5-plus　·　隔离 MySQL</p>'
    html+='<section><h2><a href="campus.html">广州大学城主测试 ↗</a></h2><p>沿用同一份下载路网与仿真车流，分别检查路网和车流的查询、修改。30 个分支，每个分支 4 个场景。每次在新会话通过附件上传原件，各项修改独立，避免相互影响。对比使用删除一条道路后的真实产物。</p>'
    html+=f'<a href="cases/matrix-ng-place_area-full.html">按地名下载过程</a>　<a href="gen/ng-place_area-full.net.xml">广州大学城 NET</a>　<a href="{seed}">生成随机车流过程</a>　<a href="campSeed/tg-random-full.rou.xml">581 辆车的 ROU</a></section>'
    html+='<table><tr><th>严格通过数</th>'+''.join('<th>'+v+'</th>' for v in modes.values())+'</tr>'
    for name,counts,size in [('广州大学城',second,30),('原始全分支测试',first,44)]:
        html+='<tr><td>'+name+'</td>'+''.join(f'<td>{v} / {size}</td>' for v in counts)+'</tr>'
    html+='</table><section><h2>独立核对依据</h2><p>下载范围为经度 113.3683159 至 113.4083159、纬度 23.0334069 至 23.0734069。路网中有 1,970 条非内部有向路段、1,362 个非内部节点。随机车流目标约 600 辆，仿真时段 0 至 3,600 秒。以下数字由实际 NET 和 ROU 解析得到，不代表现实交通量。</p>'
    html+='<ul><li>大学城中环西路 1322773462#0 原有两条车道，限速 11.11 米/秒。路口 12684994583 有两条从该段到 1322773462#1 的车道连接。全网共 7,715 条连接。</li><li>大学城中大东二路对应 1386921470#0 至 #3 四段。版本对比检验 1330333100#1 被删除且反向道路保留。</li><li>六个 600 秒区间依次发车 101、98、83、87、114、98 辆。大学城华工北路 1459193570#5 有 128 辆通过，其中 59 辆直行、69 辆左转。局部加倍后目标为 256 辆，全网 709 辆。</li></ul>'
    html+='<h2>值得优先排查的问题</h2>'
    html+='<p><a href="cases/campus-ne-set_permissions-full.html#campFollow">通行权限复测</a>中，要求只在 1322773462#0_0 禁止货车，实际提交同时带有整条道路和单车道编号。生成的 NET 中两条车道的禁行列表均被替换成 truck，原限行类型也被移除。主样本在澄清阶段停住，复测才暴露出写入错误。</p>'
    html+='<p><a href="cases/campus-nq-connections-multi.html">连接查询</a>把全网 7,715 条连接归给一个路口。<a href="cases/campus-nq-road_details-multi.html">道路详情</a>也出现了同一编号直接查得到、多轮查询却说不存在的情况。</p>'
    html+='<p><a href="cases/campus-ne-set_oneway-full.html#campFollow">单行道复测</a>连续确认仍未提交。<a href="cases/campus-ne-set_speed-full.html">修改限速</a>时，首轮已经写明默认目录，仍须补答一遍。写入成功的主样本均比对输入文件的 SHA-256 与输出文件关键字段。</p>'
    html+='<p><a href="cases/campus-nq-visualize-full.html#campViewer">查看路网</a>的首次弹窗复测因测试服务漏挂路由返回 405。补挂正式接口后，NetEdit 报缺少 session_id。<a href="campViewer/nq-visualize-full-1native.jpg">查看报错截图</a>　<a href="campViewer/nq-visualize-full-1overlay.jpg">查看正常的属性叠加图</a></p>'
    html+='<h2>重点记录</h2><ul>'
    for k,desc in [('nq-connections-multi','路口连接范围误判'),('nq-search_roads-full','同名和模糊匹配'),('nq-compare-full','两个真实路网版本的差异'),('tq-turn_ratio-full','转向比例与图表'),('te-scale_local-full','局部放大后的实际车辆数'),('ne-set_permissions-full','单车道权限目标识别')]:
        html+=f'<li><a href="cases/campus-{k}.html">{desc}</a></li>'
    html+='</ul></section><section><h2><a href="matrix.html">原始全分支测试 ↗</a></h2><p>44 个分支，包含 7 类路网生成和 7 类车流生成。真实下载直接访问外部服务。查询、修改主要使用小型受控文件。两个矩阵有重叠，输入、追问策略和并发条件各异，不能相加作为独立功能数，也不宜直接比较通过率。</p>'
    html+='<p>点击单元格查看用户消息、模型公开文本与工具参数、服务端实际动作、聊天正文、Edge 页面文字和截图。原文来自模型客户端解析后的公开返回，不含内部推理和密钥。图表与地图检查涵盖媒体描述和截图，未对所有图形逐像素验证。每项核对关键事实，不保证自由文本中每句话准确。</p><p>完整参数场景允许写入前明确确认。取消只覆盖任务收集阶段，不代表正在运行的 SUMO 作业终止。挂起恢复通过用户再次发出恢复指令。前端截图是截取时的可视窗口，长回复请展开文字。每格一次主记录，重试保留原始证据，不能据此推断稳定成功率。</p></section>'
    (base/'index.html').write_text(html+'</body></html>',encoding='utf8')

if __name__=='__main__':
    build()
