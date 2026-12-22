"""Read-only audit of recorded Edge sessions. Keep reruns separate and never select best-of-N."""
from collections import Counter, defaultdict
import json
from html import escape
from traceback import extract_tb

import branch_report as report
from network_question_report import audit
from network_questions import CASES

base = report.base
REPORT = 'verification'
BATCHES = [
    ('全部业务分支', ['auditV2', 'auditRetest', 'auditCancel', 'auditTransitions', 'auditBins', 'auditBinding', 'auditRecovery', 'auditRemaining'], 176),
    ('广州大学城路网与车流', ['campAudit', 'campRetest', 'campScope', 'campTransitions', 'campMap', 'campRecovery', 'campRemaining', 'campDeferred'], 120),
    ('补充场景', ['auditQuestions', 'auditCorrections', 'auditFiles'], 8),
]


def load(folders):
    data = defaultdict(list)
    for folder in folders:
        for file in sorted((base/folder).glob('*.json')):
            record = json.loads(file.read_text(encoding='utf8'))
            if not record.get('ended'):
                continue
            try:
                if file.stem.startswith('q'):
                    number = int(file.stem.split('-')[0][1:])
                    issues, _ = audit(folder, number, record)
                else:
                    issues = report.evaluate(record, folder)
            except (KeyError, ValueError, AssertionError, StopIteration, IndexError, OSError) as err:
                frame = extract_tb(err.__traceback__)[-1]
                issues = [f'证据不足或断言失败 {frame.name} L{frame.lineno}']
            data[file.stem].append((folder,record,issues))
    return data


def breakdown(data):
    by_group = defaultdict(Counter)
    for key, attempts in data.items():
        group, _, mode = key.split('-')
        by_group[group][mode] += int(not attempts[-1][2])
    html = '<table><thead><tr><th>业务</th>'+''.join(f'<th>{name}</th>' for name in report.modes.values())+'</tr></thead><tbody>'
    for group, counts in sorted(by_group.items()):
        size = sum(k.startswith(group+'-') for k in report.names)
        html += '<tr><td>'+report.groups[group]+'</td>'+''.join(
            f'<td>{counts[mode]} / {size}</td>' for mode in report.modes)+'</tr>'
    return html+'</tbody></table>'


def build():
    (base/'cases').mkdir(exist_ok=True)
    html = report.pagehead + '<h1>SUMO Agent · 对话与产物核查</h1>'
    html += ('<p>分支矩阵覆盖完整参数、多轮澄清、取消、挂起后插入查询并恢复。'
             '同一场景按批次先后保留全部尝试，统计取最后一次，未完成的场景不计通过。'
             '测试期间有代码修正，各批次来自启动时的版本，最近一次的汇总不能作为单一版本的一次通过率。早期中断的调试批次 auditV1 不计入矩阵。'
             '点场景查看原始输入、模型公开输出、工具记录、浏览器截图和产物。'
             '严格通过要求界面与原文证据齐全、分支操作及主要结果断言成立。自动检查无法穷尽所有自然语言表述。</p>')
    summary = {}
    for section, folders, expected in BATCHES:
        data = load(folders)
        failed = {k:v[-1][2] for k,v in data.items() if v[-1][2]}
        counts = Counter()
        rows = []
        prefix = 'campus' if folders[0].startswith('camp') else 'questions' if expected == 8 else 'matrix'
        for key, attempts in sorted(data.items(), key=lambda pair: (pair[0] not in failed, pair[0])):
            group, op, mode = key.split('-')
            campus = folders[0].startswith('camp')
            question = CASES[int(group[1:])-1][1] if group.startswith('q') else None
            link = report.detail(key,attempts,campus,question=question,report=REPORT)
            title = question or report.groups[group] + ' · ' + report.names[group+'-'+op]
            verdicts = []
            for folder,r,issues in attempts:
                css,label = report.tag(issues)
                verdicts.append(f'<a class="{css}" href="{link}#{folder}">{folder} · {label}</a>')
                counts['turns'] += len(r['turns'])
                counts['calls'] += len(r['calls'])
                counts['screenshots'] += sum(k in t for t in r['turns'] for k in ('pending','reply','native','overlay','result'))
            rows.append(f'<tr id="{prefix}-{key}"><td><a href="{link}">{escape(title)}</a></td>'
                        f'<td>{report.modes[mode] if not question else "指定问题"}</td>'
                        f'<td>{"<br>".join(verdicts)}</td><td>{escape("，".join(attempts[-1][2]))}</td></tr>')
        passed = len(data)-len(failed)
        initial = sum(not v[0][2] for v in data.values())
        print(section, initial, passed, len(data), expected, counts)
        summary[section] = dict(initial_pass=initial,latest_pass=passed,completed=len(data),expected=expected,
                                counts=counts,failed=failed)
        html += (f'<h2>{section}</h2><p>已采集 {len(data)}/{expected} 项，首测通过 {initial} 项，'
                 f'各场景最后一次通过 {passed} 项。共 {counts["turns"]} 轮输入，'
                 f'{counts["calls"]} 次模型返回，{counts["screenshots"]} 张截图。</p>'
                 + (breakdown(data) if prefix != 'questions' else '')
                 + '<h3>逐项证据</h3><p>最近一次未通过的场景排在前面。点击批次查看当次记录。</p>'
                 '<table><thead><tr><th>业务场景</th><th>交互</th><th>各次记录</th><th>最近一次未通过项</th>'
                 '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>')
    (base/(REPORT+'.html')).write_text(html+'</body></html>',encoding='utf8')
    (base/(REPORT+'.json')).write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')


if __name__ == '__main__':
    build()
