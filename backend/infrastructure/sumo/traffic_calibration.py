"""Native, bounded load measurement; demand labels are verified observations."""
import asyncio
import hashlib
import json
import math
import random
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from backend.infrastructure.artifacts import write_manifest
from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process

ALGORITHM = 'boundary-load-v3'


def normalize_metrics(metrics, baseline):
    """Junction/turn speed reductions exist even in the low-demand reference."""
    return {**metrics, 'speed_limit_ratio':metrics['speed_ratio'],
            'speed_ratio':metrics['speed_ratio']/max(.01, baseline['speed_ratio']),
            'halting_excess_fraction':max(0, metrics['halting_fraction']-baseline['halting_fraction'])}


def classify_load(metrics):
    if not metrics['inserted'] or metrics.get('observed_vehicle_samples',1)<=0:
        return 'unobserved'
    # A backlog outside the network is not evidence of congestion inside it.
    speed, halted = metrics['speed_ratio'], metrics['halting_fraction']
    if speed <= .65 and halted >= .1 and metrics['mean_queue_m'] >= 5:
        return 'heavy'
    if speed < .85 or metrics.get('halting_excess_fraction', halted) >= .05:
        return 'medium'
    return 'light'


def select_attempt(attempts, level):
    """Prefer a measured match, then the closest grade and speed band."""
    if not level or len(attempts) == 1:
        return 0
    grades = ('light', 'medium', 'heavy')
    def distance(index):
        sample = attempts[index]
        actual = sample['achieved_level']
        if actual == 'unobserved':
            return (len(grades), 0)
        speed = sample['metrics']['speed_ratio']
        # For equally heavy samples prefer the one that still moves traffic.
        if level == 'medium':
            gap = abs(speed - .75)
        elif level == 'heavy' and actual != 'heavy':
            gap = speed
        else:
            gap = -speed
        return (abs(grades.index(actual) - grades.index(level)), gap)
    return min(range(len(attempts)), key=distance)


def valid_reference(metrics, entry_lanes, *, signalized=False):
    # A single car can spend most of its time at a red light. Require observed
    # discharge and sparse traffic before attributing stops to a signal cycle.
    sparse_signal = (signalized and metrics['completed'] > 0
                     and metrics['mean_accumulation'] <= entry_lanes
                     and metrics['mean_depart_delay_s'] < 1
                     and metrics['speed_ratio'] > 0)
    return (metrics['inserted']>0 and metrics['observed_vehicle_samples']>0
            and metrics['waiting_to_depart']==0 and (metrics['halting_fraction']<=.2 or sparse_signal)
            and metrics['mean_queue_m']<=max(5,entry_lanes*1.5))


def read_metrics(directory, *, begin, end, planned):
    directory = Path(directory)
    steps = ET.parse(directory/'summary.xml').getroot().findall('step')
    warmup = begin + (end-begin)*.2
    observed = [s for s in steps if float(s.get('time')) >= warmup]
    moving = [s for s in observed if int(s.get('running', 0)) > 0]
    weight = sum(int(s.get('running')) for s in moving)
    def weighted(field, default=0):
        return sum(max(0, float(s.get(field, default)))*int(s.get('running'))
                   for s in moving)/weight if weight else default
    statistics = ET.parse(directory/'statistics.xml').getroot()
    vehicles = statistics.find('vehicles')
    inserted, running, waiting = (int(vehicles.get(k)) for k in ('inserted','running','waiting'))
    loaded = int(vehicles.get('loaded'))
    teleports = int(statistics.find('teleports').get('total'))
    collisions = int(statistics.find('safety').get('collisions'))
    trips = [v for v in ET.parse(directory/'trips.xml').getroot().findall('tripinfo')
             if float(v.get('depart', -1)) >= 0]
    def mean(field):
        return sum(max(0, float(v.get(field, 0))) for v in trips)/len(trips) if trips else 0
    queues = [sum(float(l.get('queueing_length', 0)) for l in step.iter('lane'))
              for step in ET.parse(directory/'queues.xml').getroot().findall('data')
              if float(step.get('timestep')) >= warmup]
    completed = inserted-running
    trip_statistics = statistics.find('vehicleTripStatistics')
    result = {
        'planned':planned, 'inserted':inserted, 'completed':completed, 'running':running,
        'waiting_to_depart':waiting, 'not_released':planned-inserted-waiting,
        'mean_speed_mps':weighted('meanSpeed'),
        # Uniform time samples after warmup, including steps with no vehicles.
        'mean_accumulation':weight / max(1, len(observed)),
        'production_vkm_h':3.6 * weighted('meanSpeed') * weight / max(1, len(observed)),
        'speed_ratio':weighted('meanSpeedRelative', 1),
        'halting_fraction':sum(int(s.get('halting', 0)) for s in moving)/weight if weight else 0,
        'mean_queue_m':sum(queues)/len(queues) if queues else 0,
        'max_queue_m':max(queues, default=0), 'mean_depart_delay_s':mean('departDelay'),
        'mean_pending_depart_delay_s':max(0, float(trip_statistics.get('departDelayWaiting',0))) if trip_statistics is not None else 0,
        'mean_time_loss_s':mean('timeLoss'), 'mean_waiting_time_s':mean('waitingTime'),
        'throughput_vph':completed*3600/(end-begin), 'teleports':teleports, 'collisions':collisions,
        'begin':begin, 'end':end, 'measurement_begin':warmup,
        'simulation_executed':True,
        'observed_vehicle_samples':weight,
    }
    if teleports or collisions:
        raise ValueError('负载试跑出现传送或碰撞，不能作为有效等级验证')
    # A continuous Poisson departure in the last fractional second may be due
    # after the final discrete simulation step. Keep it separate from a queue.
    if loaded != planned or inserted+waiting > planned:
        raise ValueError(f'负载试跑车辆数不一致 planned={planned} loaded={loaded} inserted={inserted} waiting={waiting}')
    if any(isinstance(v, float) and not math.isfinite(v) for v in result.values()):
        raise ValueError('负载试跑返回非有限指标')
    return result


def choose_rates(probes):
    if not probes:
        raise ValueError('路网负载标定没有有效试跑结果')
    groups = {level:[p for p in probes if classify_load(p['metrics']) == level]
              for level in ('light','medium','heavy')}
    peak = max(probes, key=lambda p:p['metrics']['throughput_vph'])
    if peak['metrics']['throughput_vph']<=0:
        raise ValueError('标定窗口内没有车辆完成行程，无法估计容量；请增加标定窗口')
    heavy = min((p['rate_vph'] for p in groups['heavy']), default=max(p['rate_vph'] for p in probes))
    light = min((p['rate_vph'] for p in groups['light']), default=max(.01, heavy*.2))
    medium = min((p['rate_vph'] for p in groups['medium'] if light < p['rate_vph'] < heavy),
                 default=(light+heavy)/2)
    return {'capacity_vph':peak['metrics']['throughput_vph'],
            'peak_at_rate_vph':peak['rate_vph'], 'rates':{'light':light,'medium':medium,'heavy':heavy},
            'heavy_observed':bool(groups['heavy']), 'probes':probes,
            'capacity_scope':'peak_completed_flow_in_bounded_network_probe'}


def effective_lane_km(net, kind, entries, exits):
    """Count usable lanes on directed entry-to-exit corridors only."""
    from .network_topology import reachable, reverse_graph
    edges = {e.getID(): e for e in net.getEdges() if not e.isSpecial() and e.allows(kind)}
    graph = {key: {t.getID() for t in edge.getAllowedOutgoing(kind) if t.getID() in edges}
             for key, edge in edges.items()}
    usable = reachable(graph, entries & edges.keys()) & reachable(reverse_graph(graph), exits & edges.keys())
    return math.fsum(lane.getLength() for key in usable
                     for lane in edges[key].getLanes() if lane.allows(kind)) / 1000


def next_random_probe(probes, lane_km, remaining):
    """Expand the range until congestion appears, then refine its lower edge."""
    heavy = [p for p in probes if classify_load(p['metrics']) == 'heavy']
    if not heavy:
        top = max(p['rate_vph'] for p in probes)
        # The lane-km prior only seeds the search, bounded by boundary supply.
        return min(4 * top, max(2 * top, 45 * lane_km)), False
    upper = min(p['rate_vph'] for p in heavy)
    lower = max((p['rate_vph'] for p in probes if p['rate_vph'] < upper
                 and classify_load(p['metrics']) in ('light', 'medium')), default=0)
    near_threshold = any(p['rate_vph'] == upper and p['metrics']['speed_ratio'] >= .45 for p in heavy)
    if lower and (upper <= lower * 1.25 or (remaining == 1 and near_threshold)):
        if sum(p['rate_vph'] == upper for p in probes) == 1:
            return upper, True
    return (lower + upper) / 2, False


def random_calibration(probes, lane_km):
    # Compare rates with equal weight. A split seed vote does not certify heavy.
    by_rate = {}
    for probe in probes:
        if classify_load(probe['metrics']) != 'unobserved':
            by_rate.setdefault(probe['rate_vph'], []).append(probe['metrics'])
    grouped = []
    for rate, samples in sorted(by_rate.items()):
        metrics = {k: math.fsum(s[k] for s in samples) / len(samples)
                   for k in ('speed_ratio','halting_fraction','halting_excess_fraction','mean_queue_m',
                             'inserted','throughput_vph','production_vkm_h','mean_accumulation')}
        grouped.append(dict(rate_vph=rate, metrics=metrics))
    result = choose_rates(grouped)
    peak = max(grouped, key=lambda p: p['metrics']['production_vkm_h'])
    reliable = [p for p in grouped if all(classify_load(s) == 'heavy' for s in by_rate[p['rate_vph']])]
    rates = result['rates']
    if reliable:
        # Prefer a measured heavy point that still moves traffic.
        viable = [p for p in reliable if p['metrics']['production_vkm_h'] >= .6 * peak['metrics']['production_vkm_h']]
        rates['heavy'] = (viable or reliable)[0]['rate_vph']
    else:
        rates['heavy'] = grouped[-1]['rate_vph']
    if rates['light'] >= rates['heavy']:
        rates['light'] = rates['heavy'] * .2
    below = [p for p in grouped if rates['light'] < p['rate_vph'] < rates['heavy']]
    last_light = max((p['rate_vph'] for p in below if classify_load(p['metrics']) == 'light'),
                     default=rates['light'])
    rates['medium'] = next((p['rate_vph'] for p in below if classify_load(p['metrics']) == 'medium'),
                           (last_light + rates['heavy']) / 2)
    return {**result, 'probes':probes, 'effective_lane_km':lane_km,
            'heavy_observed':bool(reliable), 'peak_production_vkm_h':peak['metrics']['production_vkm_h'],
            'critical_accumulation':peak['metrics']['mean_accumulation'],
            'critical_scope':'accumulation_at_peak_sampled_production'}


def cache_key(network_bytes, vehicle_class, tool_version, options, pool):
    content = json.dumps({'algorithm':ALGORITHM, 'class':vehicle_class, 'tool':tool_version,
                          'options':options, 'pool':pool}, sort_keys=True, separators=(',',':'))
    return hashlib.sha256(network_bytes+b'\0'+content.encode()).hexdigest()


def read_checked_payload(directory, key):
    if directory is None:
        return None
    try:
        path = Path(directory)/(key+'.json')
        if path.is_symlink():
            return None
        record = json.loads(path.read_text(encoding='utf-8'))
        payload = record['payload']
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
        if record['key'] != key or record['sha256'] != digest:
            raise ValueError('Cache checksum mismatch')
        return payload
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning('[仿真缓存] 校验失败，重新运行，原因 {}',exc)
        return None


def read_cache(directory, key):
    payload = read_checked_payload(directory,key)
    if payload is None:
        return None
    try:
        rates = payload['rates']
        if not all(isinstance(rates[k], (int,float)) and math.isfinite(rates[k]) and rates[k] > 0
                   for k in ('light','medium','heavy')):
            raise ValueError('Invalid cached rates')
        if not rates['light'] < rates['medium'] < rates['heavy']:
            raise ValueError('Cached rate levels are not ordered')
        baseline=payload['free_flow_reference']
        if (not isinstance(baseline['speed_ratio'],(int,float)) or not math.isfinite(baseline['speed_ratio'])
                or baseline['speed_ratio']<=0 or not 0<=baseline['halting_fraction']<=1):
            raise ValueError('Invalid cached free-flow reference')
        capacity=payload['capacity_vph']
        if not isinstance(capacity,(int,float)) or not math.isfinite(capacity) or capacity<=0:
            raise ValueError('Invalid cached measured capacity')
        if not isinstance(payload['probes'],list) or not payload['probes']:
            raise ValueError('Missing cached measurement probes')
        if 'effective_lane_km' in payload:
            for field in ('effective_lane_km','peak_production_vkm_h','critical_accumulation'):
                value = payload[field]
                if not isinstance(value, (int,float)) or not math.isfinite(value) or value <= 0:
                    raise ValueError('Invalid cached network load curve')
        for probe in payload['probes']:
            if not isinstance(probe['rate_vph'],(int,float)) or not math.isfinite(probe['rate_vph']) or probe['rate_vph']<=0:
                raise ValueError('Invalid cached probe rate')
            for field in ('throughput_vph','inserted','speed_ratio','halting_fraction','mean_queue_m'):
                value=probe['metrics'][field]
                if not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
                    raise ValueError('Invalid cached probe observation')
        return payload
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning('[容量标定] 缓存未通过完整性检查，准备重新标定，原因 {}', str(exc))
        return None


def write_cache(directory, key, payload):
    if directory is None:
        return
    root = Path(directory);root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    write_manifest(root, {'key':key,'sha256':digest,'payload':payload}, key+'.json')


def sampled_routes(parameters, pool, rate, path, *, begin=None, end=None, max_vehicles=None):
    from .traffic_common import conditional_poisson, demand_root, departures, poisson_departures
    from .traffic_io import write
    begin = parameters.begin if begin is None else begin
    end = parameters.end if end is None else end
    p = parameters.model_copy(update={'begin':begin,'end':end,'vehicle_count':None,'rate_vph':rate})
    rng = random.Random(parameters.seed)
    if p.method == 'random':
        if parameters.vehicle_count is not None:
            if max_vehicles is not None and parameters.vehicle_count > max_vehicles:
                raise ValueError('请求数量超过本次车辆预算')
            times = conditional_poisson(rng, parameters.vehicle_count, begin, end)
        else:
            times = poisson_departures(begin, end, rate, rng, max_vehicles)
        # Keep the same OD sequence when varying only the arrival intensity.
        rng = random.Random(f'route:{parameters.seed}')
    else:
        times = departures(p, rng, rate=rate)
    if max_vehicles is not None and len(times)>max_vehicles:
        raise ValueError('实际泊松样本超过标定车辆预算，未截断样本或启动试跑')
    root = demand_root(p)
    for i, depart in enumerate(times):
        vehicle = ET.SubElement(root, 'vehicle', id='traffic_'+str(i), depart=f'{depart:.6f}',
                                type='traffic_type', departLane='best')
        ET.SubElement(vehicle, 'route', edges=' '.join(rng.choice(pool)))
    return write(path, root), len(times)


async def measure(parameters, routes, directory, runtime, *, planned, begin=None, end=None):
    directory = Path(directory);directory.mkdir(parents=True, exist_ok=False)
    begin = parameters.begin if begin is None else begin
    end = parameters.end if end is None else end
    binary = find_binary('sumo', runtime.sumo_home)
    command = [str(binary), '-n',parameters.source_file, '-r',str(routes),
        '--begin',str(begin),'--end',str(end),'--seed',str(parameters.seed),
        '--route-steps','0','--time-to-teleport','-1','--no-step-log','true',
        '--summary-output',str(directory/'summary.xml'),'--summary-output.period','10',
        '--statistic-output',str(directory/'statistics.xml'),
        '--tripinfo-output',str(directory/'trips.xml'),'--tripinfo-output.write-unfinished','true',
        '--queue-output',str(directory/'queues.xml'),'--queue-output.period','10']
    try:
        async with asyncio.timeout(runtime.traffic_measure_timeout_seconds):
            await run_process(command, directory/'sumo.log')
    except TimeoutError as exc:
        raise RuntimeError(f'实际负载试跑超过独立时限 {runtime.traffic_measure_timeout_seconds} 秒') from exc
    return read_metrics(directory, begin=begin, end=end, planned=planned)


async def calibrate(parameters, net, pool, run, runtime):
    options = {'reference':'signal-discharge-v1', 'horizon':runtime.traffic_probe_seconds, 'probes':runtime.traffic_probe_limit,
               'seed':parameters.seed, 'arrival_process':parameters.arrival_process,
               'max_vehicles':runtime.traffic_max_vehicles}
    random_mode = parameters.method == 'random'
    if random_mode:
        options['search'] = 'lane-km-production-v4'
    version = await run_process([str(find_binary('sumo',runtime.sumo_home)), '--version'])
    key = cache_key(Path(parameters.source_file).read_bytes(), parameters.vehicle_class, version, options, pool)
    cached = read_cache(runtime.traffic_cache_root, key)
    if cached is not None and (not random_mode or 'effective_lane_km' in cached):
        logger.info('[容量标定] 命中有效标定缓存，复用实测峰值通行量 {:.1f} 辆/小时。', cached['capacity_vph'])
        logger.debug('标定缓存命中 key={}', key)
        return {**cached, 'cache':'hit', 'cache_key':key}
    from .network_topology import demand_boundaries
    entries, exits = demand_boundaries(net, parameters.vehicle_class)
    def lane_count(ids):
        return sum(lane.allows(parameters.vehicle_class) for key in ids for lane in net.getEdge(key).getLanes())
    entry_lanes, exit_lanes = lane_count(entries), lane_count(exits)
    logger.info('[容量标定] 无可用缓存，入口 {} 车道、出口 {} 车道，开始分级试跑。', entry_lanes, exit_lanes)
    # Lane count seeds the search only; no final level is derived from edge count.
    rate = max(60, min(entry_lanes, exit_lanes)*25)
    if random_mode:
        lane_km = effective_lane_km(net, parameters.vehicle_class, entries, exits)
        if lane_km <= 0:
            raise ValueError('没有适合当前车型的边界进出通道')
        rate = min(rate, max(60, rate * .8, 20 * lane_km))
        logger.info('[容量标定] 有效车道长度 {:.2f} 车道公里，低负载试跑从 {:.1f} 辆/小时开始。', lane_km, rate)
    repeat_seed = False
    probes = [];raw_probes=[];baseline=None;status='complete'
    started = time.monotonic()
    try:
        async with asyncio.timeout(runtime.traffic_calibration_timeout_seconds):
            with tempfile.TemporaryDirectory(prefix='sumo-capacity-') as temporary:
                directory = Path(temporary)
                for index in range(runtime.traffic_probe_limit):
                    if rate*options['horizon']/3600 > runtime.traffic_max_vehicles:
                        status='vehicle_budget';break
                    trial = parameters
                    if repeat_seed:
                        trial = parameters.model_copy(update={'seed':(parameters.seed + 1) % 2147483648})
                    routes, count = sampled_routes(trial, pool, rate, directory/f'probe-{index}.rou.xml',
                        begin=0, end=options['horizon'],max_vehicles=runtime.traffic_max_vehicles)
                    metrics = await measure(trial, routes, directory/f'probe-{index}', runtime,
                                            planned=count, begin=0, end=options['horizon'])
                    raw_probes.append({'rate_vph':rate,'metrics':metrics,'seed':trial.seed})
                    if baseline is None:
                        if random_mode and not metrics['observed_vehicle_samples']:
                            rate *= 2
                            continue
                        if not valid_reference(metrics,entry_lanes,signalized=bool(net.getTrafficLights())):
                            logger.warning('[容量标定] 发车率 {} 下未建立低负载基准，停驶比例 {:.3f}，将降低发车率。',rate,metrics['halting_fraction'])
                            rate/=4
                            continue
                        baseline={'speed_ratio':metrics['speed_ratio'],'halting_fraction':metrics['halting_fraction']}
                    probes=[{**p,'metrics':normalize_metrics(p['metrics'],baseline)} for p in raw_probes]
                    observed = probes[-1]['metrics']
                    logger.info('[标定试跑] 第 {} 轮发车率 {:.1f} 辆/小时，均速 {:.2f} 米/秒，完成 {} 辆，耗时 {:.2f} 秒。',
                                index+1, rate, observed['mean_speed_mps'], observed['completed'], time.monotonic()-started)
                    logger.debug('试跑负载 {}，相对速度 {:.3f}', classify_load(observed), observed['speed_ratio'])
                    if random_mode:
                        logger.info('[负载曲线] 种子 {}，平均在网 {:.1f} 辆，单位时间行驶总里程 {:.1f} 车公里/小时。',
                                    trial.seed, observed['mean_accumulation'], observed['production_vkm_h'])
                        remaining = runtime.traffic_probe_limit - index - 1
                        if not remaining:
                            break
                        rate, repeat_seed = next_random_probe(probes, lane_km, remaining)
                        continue
                    if sum(classify_load(p['metrics'])=='heavy' for p in probes)>=2:
                        break
                    rate*=2
                    while rate in {p['rate_vph'] for p in probes}:rate*=2
    except TimeoutError as exc:
        if not probes:
            raise RuntimeError(f'负载标定在 {runtime.traffic_calibration_timeout_seconds} 秒内未取得有效测量') from exc
        status='time_budget'
        logger.warning('[容量标定] 已达到试跑时限，仅使用已完成的测量结果。')
    if baseline is None:
        raise ValueError('未能建立可观测且无明显拥堵的低负载参照，未宣称标定成功')
    selection = random_calibration(probes, lane_km) if random_mode else choose_rates(probes)
    result = {**selection, 'free_flow_reference':baseline,'search_status':status}
    try:
        if status=='complete':write_cache(runtime.traffic_cache_root, key, result)
    except OSError as exc:
        logger.warning('[容量标定] 本次标定结果未能写入缓存，原因 {}', str(exc))
    logger.info('[容量标定] 峰值通行量 {:.1f} 辆/小时，轻、中、重发车率分别为 {:.1f}、{:.1f}、{:.1f}。',
                result['capacity_vph'], *(result['rates'][level] for level in ('light','medium','heavy')))
    run.content['calibration'] = {**result,'cache':'miss','cache_key':key};run.save()
    return {**result,'cache':'miss','cache_key':key}
