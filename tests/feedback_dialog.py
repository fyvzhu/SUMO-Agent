"""A/B real API trials. Simulator facts stay separate from observations."""
import os
os.environ.setdefault("DIALOGUE_EVAL_RUN", "agent_feedback")
from clarify_adaptive import *
from loguru import logger

logger.remove()
ENHANCED = PROMPT2 + """
技能契约补充（应用于以上工具）
每个工具行的 @角色 是独立输入。路网以外的 CSV、XML、轨迹与区域文件均不能替代路网。路网创建无需已有路网。
下载类以区域来源区分，文件范围使用 area，bbox 仅用于直接给坐标。中心半径换算成千米。grid 四项全部必需。
q.* 是文字或可视化入口，draw.* 直接绘图，比较或差异图需要两个版本。edit.* 作用于路网，车道与道路标识分开。仅允许某车型用 allow。
gen.* 作用于新车流，全部需要 source_file。random 强度、总数、小时流率三选一。od_pair 批量只需要路网和 edge_od，单组起终点和数量或流率必须齐全。geo_od 的 od_data 是坐标表。taz_od 需要分区与矩阵，turn_ratio 同时需要入口量与转向表。detector 按编号和分钟测量都需要映射，按道路计数不要求映射。明确提及候选池时需 route_pool。gps 需要轨迹文件。
stat.* 和 change.* 操作已有车流，两个源文件缺一不可，即使之前已提供其中一个。stat.turn_ratio 的 approach 是进口道路。change.adjust_od 需要两个时刻及车型，adjust_vehicles 需要方向、数量和车型。缩放因子为 1 加有符号的变化比例。保持总量的分流用 reroute。不要根据文件名猜测用户想执行哪项操作。
只收到宽泛需求或文件时先确定具体操作。收到补充后对照所选工具全部参数和角色，已经提供的保持不变。不能用自造文件代号补缺。"""

def initial(case, v):
    if v != 6:
        return prepare(case, v)
    start, pending = prepare(case, 3)
    if case['files']:
        start = pending.pop(next(iter(case['files']))) + '。' + start
    else:
        start = '请协助我完成任务，' + start
    return start, pending

def pending_after(case, rec):
    _, pending = initial(case, rec['v'])
    for key in rec['sent']:
        pending.pop(key)
    return pending

def respond_to(case, rec, ask):
    pending = pending_after(case, rec)
    before = set(pending)
    user = answer(case, ask, pending)
    if user:
        rec['sent'].extend(before - set(pending))
    return user

async def decide(llm, rec, prompt, msg, internal=False):
    history = [('system', prompt)]
    for step in rec['steps']:
        history.extend([('human', step['user']), ('ai', step['raw'])])
    for attempt in range(3):
        try:
            result = await llm.ainvoke(history + [('human', msg)])
            break
        except Exception as exc:
            rec.setdefault('transport', []).append(type(exc).__name__)
            if attempt == 2:
                raise
            await asyncio.sleep(2**attempt)
    rec['tokens'] += (result.usage_metadata or {}).get('total_tokens', 0)
    obj = json.loads(result.content)
    skill, fixed, _ = tools.get(obj['tool'], ('', {}, ''))
    obj['skill'] = skill
    if any(obj['params'].get(k, v) != v for k, v in fixed.items()):
        raise ValueError('inconsistent tool')
    obj['params'].update(fixed)
    rec['steps'].append(dict(user=msg, raw=result.content, reply=obj, internal=internal))
    return obj

async def trial(llm, sem, arm, k, case, v):
    dest = RUN/arm/f'{k}-{v}.json'
    if dest.exists():
        return
    async with sem:
        start = time.monotonic()
        rec = dict(key=k, v=v, model=get_llm().model_name, refs={}, steps=[], sent=[], tokens=0)
        user, _ = initial(case, v)
        try:
            for i in range(7):
                obj = await decide(llm, rec, PROMPT2 if arm=='A' else ENHANCED, expose(user, rec['refs']))
                if not obj['ask'] or i == 6:
                    break
                user = respond_to(case, rec, obj['ask'])
                if not user:
                    break
        except Exception as e:
            rec['error'] = type(e).__name__
        rec.update(complete=not pending_after(case, rec), elapsed=round(time.monotonic()-start, 2))
        save(dest, rec)
        print(arm, k, v, len(rec['steps']), rec.get('error',''), flush=True)

def client():
    return get_llm().bind(response_format={'type':'json_object'}, max_tokens=480)

async def run():
    for arm in 'AB':
        (RUN/arm).mkdir(exist_ok=True)
    llm = client()
    sem = asyncio.Semaphore(int(os.getenv('EVAL_WORKERS','16')))
    jobs = [(arm,k,c,v) for k,c in matrix().items() for v in range(1,7) for arm in 'AB']
    for _, _, c, v in jobs:
        initial(c, v)
    random.Random(2912).shuffle(jobs)
    await asyncio.gather(*(trial(llm, sem, *job) for job in jobs))

if __name__ == '__main__':
    asyncio.run(run())
