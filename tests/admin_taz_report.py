"""Create an offline interactive comparison from the trial, with no frontend imports."""
from admin_taz_trial import OUT, PLACES
from xml.etree import ElementTree as ET
import numpy as np
from html import escape
import json, csv

def read(path):
    return json.loads(path.read_text(encoding='utf8'))

def table(path):
    with path.open(encoding='utf-8-sig') as fh:
        return list(csv.DictReader(fh))

def panel(key):
    folder=OUT/key
    info=read(folder/'report.json')
    data=np.load(folder/'points.npz')
    x,y,ids,target=(data[k] for k in ('x','y','ids','target'))
    factor=np.cos(np.deg2rad(y.mean()))
    scale=min(720/((x.max()-x.min())*factor),520/(y.max()-y.min()))
    cx,cy=(x.max()+x.min())/2,(y.max()+y.min())/2
    def xy(a,b):
        return round(380+(a-cx)*scale*factor,1),round(280-(b-cy)*scale,1)
    def dots(mask,color):
        points={xy(a,b) for a,b in zip(x[mask],y[mask])}
        d=''.join(f'M{a},{b}h.8' for a,b in sorted(points))
        return f'<path d="{d}" stroke="{color}" stroke-width="1.45" stroke-linecap="round" opacity=".75"/>'
    view='<svg viewBox="0 0 760 560" aria-label="行政分区和路段中点">'+dots(~target,'#c3ccd4')
    if not info['level']:
        return view+dots(target,'#a88438')+'</svg>', '行政边界不完整', f'发现 {info["relations"]} 条行政区关系，缺少完整边界。未生成分区，保留原路网。', ''
    polygons=read(folder/'zones.geojson')['features']
    row=info['levels'][str(info['level'])]
    mapped={e for z in ET.parse(folder/'zones.taz.xml').findall('taz') for e in z.get('edges').split()}
    mask=np.isin(ids,list(mapped))
    assert mask.sum()==row['mapped']
    colors=['#087f78','#365baf','#b65422','#8155ae','#3b8139','#a13962']
    for i,feature in enumerate(polygons):
        color=colors[i%len(colors)]
        coords=feature['geometry']['coordinates']
        path=''.join('M'+' '.join('%s,%s'%xy(a,b) for a,b in ring)+'Z' for poly in coords for ring in poly)
        view+=f'<path class="region" fill-rule="evenodd" d="{path}" stroke="{color}" fill="{color}" fill-opacity=".17"><title>{escape(feature["properties"]["name"])}</title></path>'
    view+=dots(target & ~mask,'#af7338')+dots(mask,'#21485d')+'</svg>'
    counts={z['zone_id']:z for z in table(folder/'usable.csv')}
    rows=''
    for i,z in enumerate(table(folder/'zones.csv')):
        c=counts[z['zone_id']]
        rows+=f'<tr><td><i style="background:{colors[i%len(colors)]}"></i>{escape(z["name"])}</td><td>{z["edge_count"]}</td><td>{c["sources"]}</td><td>{c["sinks"]}</td></tr>'
    title=f'{len(polygons)} 个分区 · 已匹配 {len(mapped):,} 条道路'
    sim=read(folder/'connected.json')
    assert 'error' in read(folder/'simulation.json') and sim['exact_od']
    scope=info['parent'] or '所下载路网'
    text=f'{scope}范围内 {row["scope"]:,} 条道路，覆盖 {len(mapped)/row["scope"]:.2%}。整张路网含 {len(ids):,} 条道路，覆盖 {len(mapped)/len(ids):.2%}。'
    text+=f'<p>直接从区内道路抽样时有车辆找不到路线。按方向筛选后，{sim["od_pairs"]} 组 OD 计划 {sim["requested"]} 辆，生成 {sim["generated"]} 辆，仿真 7200 秒内到达 {sim["arrived"]} 辆。</p>'
    links="".join(f'<a href="{key}/{file}">{label}</a>' for file,label in [
        ('connected.taz.xml','TAZ XML'),('zones.geojson','GeoJSON'),('zones.zip','Shapefile ZIP'),
        ('zones.csv','编号对照表'),('synthetic_od.csv','测试 OD')])
    grid='<div class="grid"><table><thead><tr><th>分区</th><th>道路</th><th>可出发</th><th>可到达</th></tr></thead><tbody>'+rows+'</tbody></table></div>'
    return view,title,text,links+grid

html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>行政区如何映射到交通分区</title>
<style>
body{background:#f3f6fa;color:#18324a;font:15px/1.7 "Microsoft YaHei",sans-serif;margin:3% auto;max-width:1240px;padding:0 3%}
h1,h2{margin:0}h2{font-size:21px}p{margin:8px 0 14px}nav{margin:22px 0}
button,a{font:inherit;cursor:pointer;margin:0 8px 6px 0;border:0;border-radius:7px;padding:7px 16px;background:#fff;color:#00756d}
button.active{background:#00756d;color:white}a{display:inline-block;font-size:13px;background:#e9f5f4;padding:4px 8px}
section{display:none;background:white;border-radius:16px;padding:22px;gap:24px;grid-template-columns:1.45fr 1fr}
section.active{display:grid}svg{display:block;width:100%;background:#fafbf9;border-radius:10px}path:not(.region){pointer-events:none}.region:hover{fill-opacity:.42}
small{color:#586d7d;display:block;margin-top:12px}table{width:100%;border-collapse:collapse;text-align:right}
.grid{max-height:277px;overflow:auto}td,th{border-bottom:1px solid #e8edf1;padding:6px 4px}th{position:sticky;top:0;background:white}
td:first-child,th:first-child{text-align:left}i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
@media(max-width:800px){section.active{display:block}h1{font-size:23px}h2{margin-top:14px}}
</style>
<h1>行政区如何映射到交通分区</h1>
<p>五份真实 OSM 样本 · 乘用车路网 · 合成 OD 需求 · 固定种子 42</p><nav>"""
keys=['chancheng','tianhe','baoan','university','tiananmen']
html+=''.join(f'<button onclick="show({i})">{PLACES[k]}</button>' for i,k in enumerate(keys))+'</nav>'
for k in keys:
    view,title,text,details=panel(k)
    html+=f'<section><div>{view}<small>彩色区域为分区边界，深色点为已匹配道路中点，棕色点为未匹配道路中点，浅灰点位于目标行政区外。</small></div><div><h2>{title}</h2><p>{text}</p>{details}</div></section>'
html+="""<small>数据 © OpenStreetMap contributors · 仅用于验证流程。道路按有向 Edge 计数，覆盖率按道路中点计算。出发和到达候选取决于各道路与最大强连通分量的通行方向。测试 OD 每组 5 辆，发车时段为前 600 秒，不代表实测交通需求。</small>
<script>function show(n){for(const kind of ['button','section'])document.querySelectorAll(kind).forEach((el,i)=>el.classList.toggle('active',i===n))}show(0)</script></html>"""
(OUT/'index.html').write_text(html,encoding='utf8')
