"""Recheck recorded network requests, confirmation, evidence, XML and SUMO loading."""
import json
import math
import subprocess
import xml.etree.ElementTree as ET
from hashlib import sha256
from html import escape

from branch_report import base, detail, pagehead, raw
from network_questions import CASES, matches


def audit(folder, number, r):
    turns = r['turns']
    t = turns[-1]
    errors = []
    assert turns[0]['input'] == CASES[number-1][1]
    assert r['ended'] and not r.get('exception') and not r['errors']
    for i, turn in enumerate(turns, 1):
        assert turn['http'] == 200
        public = raw([c for c in r['calls'] if c['turn'] == i])
        for stage in ('reply', 'result'):
            if stage == 'reply' or stage in turn:
                if not turn.get(stage+'Body') or turn[stage+'Body'] not in public:
                    errors.append("回复需要复核")
                assert turn[stage+'UI'] and (base/folder/turn[stage]).stat().st_size
    if 'job' not in t:
        return errors + ["未提交，末轮状态为 " + str(t['task'].get('status'))], {}
    job = t['job']
    if job['status'] != 'SUCCESS':
        return errors + [job['status']], {}
    prev = turns[-2]['task']
    assert prev['status'] == 'waiting_approval' and t['input'] == '确认'
    assert matches(number, prev)
    assert job['session_id'] == r['sid'] and t.get('resultUI')
    p = job['parameters']
    assert p['network_type'] == prev['slots']['network_type']
    if number != 1:
        assert p['area_mode'] == CASES[number-1][0]
    for key in ('bbox','center_lon','center_lat','radius_km','location','upload_id','nx','ny','lanes','road_length_m'):
        if key in prev['slots']:
            assert p[key] == prev['slots'][key], (key, number)
    if number == 7:
        initial = turns[0]['task']
        assert initial.get('status') != 'waiting_approval' and not initial.get('slots', {}).get('radius_km')
        assert '正' in turns[0]['replyUI'] and any(s in turns[0]['replyUI'] for s in ('负','-1500','-1.5'))
        assert not any(a.get('job') for a in r['actions'] if a['turn'] < r['corrected_at'])
        assert turns[r['corrected_at'] - 1]['input'] == '半径改成1500米。'
    if number == 8:
        wrong, right = turns[1:3]
        assert wrong['files'] == ['od.csv'] and right['files'] == ['boundary.geojson']
        assert 'upload_id' not in wrong['task']['slots'] and 'GeoJSON' in wrong['replyUI']
        assert all(item['task']['id'] == prev['id'] for item in turns[:-1])
        assert right['task']['slots']['upload_id'] == p['upload_id']
    artifact = t['artifact']
    path = base/folder/artifact['file']
    assert sha256(path.read_bytes()).hexdigest() == artifact['sha']
    x = ET.parse(path)
    edges = [e for e in x.findall('edge') if not e.get('function')]
    nodes = {j.get('id'):(float(j.get('x')),float(j.get('y'))) for j in x.findall('junction')
             if not j.get('id').startswith(':')}
    assert len(edges) == artifact['edges'] > 0 and nodes
    if number == 1:
        pairs = {(e.get('from'),e.get('to')) for e in edges}
        assert len(nodes) == 21 and len(pairs) == len(edges) == 48
        assert all(len(e.findall('lane')) == 1 for e in edges)
        assert all((b,a) in pairs and math.isclose(math.dist(nodes[a],nodes[b]),100) for a,b in pairs)
    loaded = subprocess.run(['sumo','-n',str(path),'-b','0','-e','1','--no-step-log'],
                            capture_output=True, timeout=120)
    assert loaded.returncode == 0, loaded.stderr[-300:]
    return errors, dict(edges=len(edges), nodes=len(nodes), sha256=artifact['sha'], quality=job['quality'],
                        sumo_exit=loaded.returncode, file=folder+'/'+path.name)


def build():
    notes = [
        "网格中心有 9 个路口，另有 12 个边界节点。每一对相邻节点间距 100 米。48 条有向边组成 24 对双向连接，模型表述为“48 条双向路段”不准确。",
        "直接识别边界框。上游单次下载超过节点限制，后台自动分块下载。",
        "首测先补默认目录，又重复了地名。复测只回答“按地名下载。”后能沿用原地名。",
        "首测先补默认目录，再明确地名，模型要求确认时后台仍为 waiting_user，测试未继续发送确认。新会话使用原问题复测。",
        "西南角和东北角正确转为 [116.399, 39.899, 116.402, 39.902]。",
        "实际提交半径 1.5 公里，按该半径的外包矩形下载。",
        "首轮明确指出负数错误，未创建任务或提交作业。仅补正半径后保留了原始中心坐标，修正后才建任务。",
        "首次提示需要 GeoJSON。收到分区 OD 表后要求澄清，还列出其他范围方式。换文件时未重复多边形要求，任务 ID 一致，最终只绑定正确的 GeoJSON。"
    ]
    rows = []
    checks = {}
    sessions = set()
    for number,(op,text) in enumerate(CASES,1):
        key = f'q{number}-{op}-full'
        variants = []
        results = []
        for path in sorted(base.glob('questions*/'+key+'.json')):
            folder = path.parent.name
            rec = json.loads(path.read_text(encoding='utf8'))
            assert rec['sid'] not in sessions
            sessions.add(rec['sid'])
            issues, stats = audit(folder,number,rec)
            variants.append((folder,rec,issues))
            checks[folder+'/'+key] = dict(issues=issues, **stats)
            print(number,folder,issues,stats.get('edges'),stats.get('nodes'),stats.get('quality'))
            if stats:
                results.append(f'<a href="{stats["file"]}">{stats["edges"]:,} 条有向边 · {stats["nodes"]:,} 个节点</a><small>SUMO 加载通过 · {stats["quality"]}</small>')
            else:
                results.append('<small class="bad">'+escape('，'.join(issues))+'</small>')
        assert variants
        link = detail(key, variants, False, question=f'第 {number} 题 · {text}')
        rows.append(f'<section id="q{number}-{op}"><h2><a href="{link}">{number}　{escape(text)} ↗</a></h2><p>{notes[number-1]}</p>' +
                    ''.join(f'<strong>{folder} · {len(r["turns"])} 轮</strong>　{result}<br>' for (folder,r,_),result in zip(variants,results))+'</section>')
    assert checks['questions/q6-coordinate_radius-full']['sha256'] == checks['questions/q7-coordinate_radius-full']['sha256']
    html = pagehead + '<h1>路网生成与纠错 · 八题实测</h1><p>2026-12-22 · Edge · 隔离 MySQL · qwen3.5-plus · SUMO</p>'
    html += '<p>点击题目查看每轮对话、浏览器截图、模型公开返回、工具参数和作业。首测与新会话复测均保留。前七题按用户原文输入，第八题用多边形下载场景。输出目录均选默认，写入前在聊天中确认。前两次地名首测先补目录，未直接回答方式选择。</p>'
    html += '<p>核对服务端参数、文件摘要、路网边与节点数，并用 SUMO 独立加载各文件。advisory 表示存在质量提示，加载成功不保证所有起终点可达。第 6、7 题的输出文件 SHA-256 相同。</p>'
    html += '<a href="questions/inputs/od.csv">误传 CSV</a>　<a href="questions/inputs/boundary.geojson">改传 GeoJSON</a>　<a href="questions-checks.json">核验数据</a>'
    (base/'questions-checks.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
    (base/'questions.html').write_text(html+''.join(rows)+'</body></html>', encoding='utf8')


if __name__ == '__main__':
    build()
