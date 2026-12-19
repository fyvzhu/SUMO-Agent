"""Offline post-hoc checks on the saved decisions only. Never changes trial scores."""
from collections import Counter
import json

import agent_variants as av
from agent_policy import clean, layered
from clarify_execute import bind, normalized


def format_replay(x,a,case):
    d=json.loads(x['steps'][-1]['raw'])
    if not any(k.startswith('@') for k in d['files']) and d['params'].get('view')!='text':
        return None
    files={k.removeprefix('@'):v for k,v in d['files'].items()}
    assert len(files)==len(d['files'])
    d['files']=files
    if d['params'].get('view')=='text':
        d['params'].pop('view')
    r=av.parse(clean(json.dumps(d),av.catalog_for(a)),a)
    users=[s['user'] for s in x['steps'] if not s['internal']]
    obj,err=av.driver.decode(json.dumps(r),x['refs'],users,layered,False)
    skill=case['skill']
    if err or obj['ask'] or obj['skill']!=skill:
        return False
    bound={k:x['refs'][v] for k,v in obj['files'].items()}
    if bound!=case['files']:
        return False
    return normalized(skill,bind(skill,obj['params'],bound))==normalized(skill,bind(skill,case['params'],bound))


def audit():
    cases=av.matrix()
    for arm in 'LMN':
        changes=Counter()
        paths=list((av.RUN/arm).glob('*.json'))
        assert len(paths)==372
        for f in sorted(paths):
            x=json.loads(f.read_text(encoding='utf8'))
            if x['v']==5:
                continue
            if x.get('error') and x['complete']:
                result=format_replay(x,arm,cases[x['key']])
                if result is not None:
                    print(arm,f.name,'格式规范化后提案匹配',result)
            for s in x['steps']:
                review=s.get('review',{})
                if not review.get('changed'):
                    continue
                before,after=(json.loads(review[k]) for k in ('proposal','raw'))
                diff={k for k in ('tool','params','files','ask') if before.get(k)!=after.get(k)}
                changes['涉及业务字段' if diff-{'ask'} else '只改变提问' if diff else '四字段相同']+=1
        if changes:
            print(arm,changes)


if __name__=='__main__':
    audit()
