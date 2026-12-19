"""Offline consistency checks for the paired evaluation. No LLM or SUMO calls."""
from feedback_execute import check, tools, RUN, load, matrix, initial, expose, respond_to, pending_after
from collections import Counter
import csv


def audit():
    cases = matrix()
    for key, case in cases.items():
        refs = {f'F{i}': name for i, name in enumerate(case['files'].values(), 1)}
        tool, = [alias for alias, (s, fixed, _) in tools.items()
                 if s == case['skill'] and all(case['params'].get(k) == value for k, value in fixed.items())]
        check(dict(tool=tool, skill=case['skill'], params=case['params'],
                   files=dict(zip(case['files'], refs))), refs)
    print('Valid fixture contracts', len(cases))
    with (RUN/'trials.csv').open(encoding='utf-8-sig', newline='') as fp:
        rows = list(csv.DictReader(fp))
    assert len(rows) == 24 * len(cases)
    for arm in 'ABCD':
        selected = [r for r in rows if r['arm'] == arm]
        assert {(r['key'], int(r['v'])) for r in selected} == {
            (k,v) for k in cases for v in range(1,7)}
        stats = Counter()
        for row in selected:
            v = int(row['v'])
            key = row['key']
            case = cases[key]
            rec = load(RUN/arm/f'{key}-{v}.json')
            assert rec['key']==key and rec['v']==v
            state = dict(sent=[],v=v)
            refs = {}
            prev = None
            for step in rec['steps']:
                if not step['internal']:
                    user = initial(case,v)[0] if prev is None else respond_to(case,state,prev['ask'])
                    assert user and expose(user,refs) == step['user'], (key,v,arm)
                prev = step['reply']
            if not rec.get('error'):
                assert refs==rec['refs'] and state['sent']==rec['sent']
            stats['transport_errors'] += len(rec.get('transport',[]))
            if v==5:
                continue
            stats['multi'] += 1
            stats['multi_pass'] += int(row['success'])
            stats['mode'] += int(row['mode'])
            stats['user_budget_hit'] += int(int(row['turns'])>=7 and bool(prev and prev.get('ask')))
            if row['reason']=='未收齐即停止':
                pending = pending_after(case,rec)
                stats['goal_unasked'] += int('goal' in pending)
                stats['missing_info_but_tool_ran_ok'] += int(row['invoked']=='1' and not row['issue'])
                stats['goal_missing_with_q.summary'] += int('goal' in pending and row['tool']=='q.summary')
                stats['goal_missing_with_draw.network'] += int('goal' in pending and row['tool']=='draw.network')
        print(arm,dict(stats))


if __name__=='__main__':
    audit()
