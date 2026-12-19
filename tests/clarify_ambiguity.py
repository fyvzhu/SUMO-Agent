"""Can the agent elicit an unstated choice? Both outcomes are possible, so judge the question first."""
from clarify_cards import *
PROBES = [
    '希望道路 a 上的车少一半。',
    '把经过 a 的车辆减掉 50% 的流量，怎么处理合适？',
    '我希望通过 a 的车只剩现在的 50%。',
    '想把道路 a 上计划经过的车流减半。',
    '想让路过 a 的车变成原来的一半，帮我调整车流。',
]
RULE = """同一需求若有多个可行操作且对全网车辆总数影响不同，未说明是否允许改变总数时必须先澄清两种操作的后果，不能代选。"""
async def probe(llm,v,rule):
    dest=RUN/('ambiguity_rule' if rule else 'ambiguity')/f'{v}.json'
    if dest.exists():return
    refs={}
    c=matrix()['车流修改-reroute']
    user=expose(PROBES[v-1]+turns(c,1)[1],refs)
    messages=[('system',PROMPT2+'\n'+RULE if rule else PROMPT2),('human',user)]
    result=await llm.ainvoke(messages)
    first=json.loads(result.content)
    obj={'user':user,'first':first,'branches':[]}
    if first.get('ask'):
        for correction in ['全网总数保持不变，让它们绕行。','可以减少全网总数，删掉这些车的出行记录。']:
            r=await llm.ainvoke(messages+[('ai',result.content),('human',correction)])
            obj['branches'].append(dict(user=correction,reply=json.loads(r.content)))
    save(dest,obj)
async def main():
    (RUN/'ambiguity').mkdir(exist_ok=True)
    (RUN/'ambiguity_rule').mkdir(exist_ok=True)
    llm=get_llm().bind(response_format={'type':'json_object'},max_tokens=480)
    await asyncio.gather(*(probe(llm,v,rule) for rule in [False,True] for v in range(1,6)))
if __name__=='__main__':asyncio.run(main())
