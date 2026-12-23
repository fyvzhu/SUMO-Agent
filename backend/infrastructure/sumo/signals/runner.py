"""Each run has its own SUMO process, TraCI connection and output files."""
import asyncio
import subprocess
import threading
from xml.etree import ElementTree as ET

from backend.infrastructure.logging import logger
from .controllers import REGISTRY, program
from .metrics import measure


def write_xml(root, path):
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def config(path, network, demand, extras, begin, end, seed, gui=None):
    root = ET.Element('configuration')
    inputs = ET.SubElement(root, 'input')
    ET.SubElement(inputs, 'net-file', value=network.name)
    ET.SubElement(inputs, 'route-files', value=demand.name)
    if extras:
        ET.SubElement(inputs, 'additional-files', value=','.join(p.name for p in extras))
    time = ET.SubElement(root, 'time')
    ET.SubElement(time, 'begin', value=str(begin))
    ET.SubElement(time, 'end', value=str(end))
    ET.SubElement(ET.SubElement(root, 'random_number'), 'seed', value=str(seed))
    if gui:
        ET.SubElement(ET.SubElement(root, 'gui_only'), 'gui-settings-file', value=gui.name)
    write_xml(root, path)


def simulate(binary, files, params, strategy, seed, replay, stop):
    import traci
    from traci import constants as tc
    from sumolib.miscutils import getFreeSocketPort
    net = files['network']
    work = net.parent
    spec = REGISTRY[strategy]
    extra = ET.Element('additional')
    seen = set()
    for phase in ET.parse(net).findall('tlLogic'):
        if phase.get('id') not in seen:
            extra.append(program(phase, spec.actuated))
            seen.add(phase.get('id'))
    if not seen:
        raise ValueError('路网没有信号灯，请换用有信号控制的路网。')
    raw = work/'record.xml'
    if replay:
        ET.SubElement(extra, 'timedEvent', type='SaveTLSProgram', dest=raw.name)
    active = work/'active.add.xml'
    write_xml(extra, active)
    cfg = work/'run.sumocfg'
    extras = [files[k] for k in ('stops','poly') if k in files]
    config(cfg, net, files['routes'], [*extras,active], params.begin, params.end, seed)
    port = getFreeSocketPort()
    log = work/'sumo.log'
    trip = work/'tripinfo.xml'
    with log.open('wb') as output:
        process = subprocess.Popen([str(binary), '-c', cfg.name, '--remote-port', str(port),
            '--no-step-log', '--tripinfo-output', trip.name, '--tripinfo-output.write-unfinished',
            '--tripinfo-output.write-undeparted'], cwd=work, stdout=output, stderr=subprocess.STDOUT)
        try:
            conn = traci.connect(port, proc=process, waitBetweenRetries=.1, numRetries=100)
            try:
                data = drive(conn, tc, spec, params, stop)
            finally:
                conn.close(False)
            if process.wait(timeout=15):
                raise RuntimeError('SUMO 未正常退出')
        except Exception as exc:
            output.flush()
            detail = log.read_bytes()[-1600:].decode('utf8', 'replace')
            raise RuntimeError(f'SUMO {strategy} seed={seed} {exc} {detail}') from exc
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    if replay:
        root = ET.parse(raw).getroot()
        if {p.get('id') for p in root.findall('tlLogic')} != seen:
            raise ValueError('信号回放记录不完整')
        for p in root.findall('tlLogic'):
            p.set('programID', 'recorded-'+strategy)
            p.set('offset',str(params.begin))
        write_xml(root, replay)
    return dict(strategy=strategy, seed=seed, **measure(trip, *data))


def trip_signature(path):
    return {item.get('id'): tuple(item.get(key) for key in ('depart','arrival','duration','waitingTime'))
            for _,item in ET.iterparse(path) if item.tag=='tripinfo'}


async def verify_replay(binary, cfg):
    from ..process_runner import run_process
    target = cfg.parent/'check.xml'
    await run_process([str(binary), '-c', str(cfg), '--no-step-log', '--tripinfo-output',str(target),
                       '--tripinfo-output.write-unfinished','--tripinfo-output.write-undeparted'])
    original = trip_signature(cfg.parent/'tripinfo.xml')
    repeated = trip_signature(target)
    differences = sum(original.get(k)!=repeated.get(k) for k in original.keys() | repeated.keys())
    if differences:
        raise RuntimeError(f'回放有 {differences} 辆车的出发、到达或等待时间与原运行不同')
    logger.info('[信号回放] {} 已复核 {} 辆车的出发、到达、行程及等待时间',cfg.name,len(original))


def drive(conn, tc, spec, params, stop):
    tls = conn.trafficlight
    incoming, watched, vias = set(), set(), set()
    drivers = []
    for junction in tls.getIDList():
        links = tls.getControlledLinks(junction)
        incoming.update(link[0] for group in links for link in group if link[0])
        if spec.driver:
            current = tls.getProgram(junction)
            phases = next(p.phases for p in tls.getAllProgramLogics(junction) if p.programID == current)
            driver = spec.driver(tls, junction, phases, links, params.begin)
            if driver.enabled:
                drivers.append(driver)
                for up, down, via in driver.moves.values():
                    watched.update(up, down)
                    vias.update(via)
    if not incoming:
        raise ValueError('没有受控进口车道')
    watched.update(incoming)
    halt, number = tc.LAST_STEP_VEHICLE_HALTING_NUMBER, tc.LAST_STEP_VEHICLE_NUMBER
    for lane in watched | vias:
        conn.lane.subscribe(lane, (halt,number) if lane in vias else (halt,))
    sim = conn.simulation
    sim.subscribe([tc.VAR_TELEPORT_STARTING_VEHICLES_NUMBER, tc.VAR_COLLIDING_VEHICLES_NUMBER])
    queued = teleports = collisions = 0
    for now in range(params.begin+1, params.end+1):
        if stop.is_set():
            raise asyncio.CancelledError()
        conn.simulationStep()
        lanes = conn.lane.getAllSubscriptionResults()
        queues = {lane:lanes[lane][halt] for lane in watched}
        queued += sum(queues[lane] for lane in incoming)
        stats = sim.getSubscriptionResults()
        teleports += stats[tc.VAR_TELEPORT_STARTING_VEHICLES_NUMBER]
        collisions += stats[tc.VAR_COLLIDING_VEHICLES_NUMBER]
        if drivers and now < params.end:
            occupancy = {lane:lanes[lane][number] for lane in vias}
            for driver in drivers:
                driver.step(now, queues, occupancy)
    return queued, len(incoming)*(params.end-params.begin), teleports, collisions


async def run_seed(*args):
    stop = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(simulate, *args, stop))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)
        logger.info('[信号实验] 已关闭当前仿真连接和进程')
        raise
