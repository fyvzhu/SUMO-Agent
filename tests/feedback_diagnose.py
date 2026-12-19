"""Offline diagnostics. Never supplies data to the agent or modifies the scoring rule."""
import csv
import json
import os
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).parent / 'results' / os.getenv('DIALOGUE_EVAL_RUN', 'agent_feedback')


def record(folder, name):
    return json.loads((ROOT / folder / name).read_text(encoding='utf8'))


def stage(rec, run, step):
    if step.get('asked'):
        return '末次提问已送达模拟用户'
    if rec.get('error') or step.get('issue'):
        return '执行前拦截'
    if step['reply']['ask']:
        return '轮次上限'
    if run['invoked']:
        return '调用后未达标'
    return '未调工具'


def diagnose(arm):
    with (ROOT / f'trials_{arm}.csv').open(encoding='utf-8-sig',newline='') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len({(r['key'], r['v']) for r in rows}) == 372
    failures = []
    for single in (False,True):
        counts = Counter()
        causes = Counter()
        for row in rows:
            if (row['v']=='5') != single:
                continue
            name = row['key']+'-'+row['v']+'.json'
            rec, run = record(arm,name),record('run_'+arm,name)
            steps = rec['steps']
            final = steps[-1]
            ok = int(row['success'])
            if arm=='G':
                prev = record('F',name)['steps']
                assert [s['raw'] for s in steps[:len(prev)]] == [s['raw'] for s in prev]
                if rec.get('recheck'):
                    counts['复查'] += 1
                    counts['复查新增调用后成功' if len(steps)>len(prev) else '复查无新增调用成功'] += ok
            counts['首次试执行'] += record('run_'+arm+'0',name)['invoked']
            counts['最终调用'] += run['invoked']
            counts['无额外模型调用成功' if not int(row['internal']) else '经反馈成功'] += ok
            if ok:
                assert run['invoked'] and not run['issue'] and rec['complete'] and not final['reply']['ask']
                continue
            label = stage(rec,run,final)
            causes[label] += 1
            failures.append(dict(arm=arm,case=name[:-5],stage=label,score=row['reason'],
                missing=row['pending'],users=' / '.join(s['user'] for s in steps if not s['internal']),
                ask=final['reply']['ask'],issue=final['issue'] or run['issue'] or row['diagnosis'],
                proposal=final['raw']))
        print(arm,'完整' if single else '多轮',dict(counts),dict(causes))
    return failures


if __name__=='__main__':
    assert (ROOT/'prompt_H.txt').read_bytes()==(ROOT/'prompt_G.txt').read_bytes()
    fails = diagnose('G')+diagnose('H')
    with (ROOT/'diagnostics_GH.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(fails[0]))
        writer.writeheader()
        writer.writerows(fails)
