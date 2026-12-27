"""Loopback MyLight API fixture. Synthetic metrics, replay from the uploaded NET."""
from contextlib import contextmanager
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from threading import Thread
import time
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from backend.config.config import settings

CATALOG = [
    dict(id='fixed_time', name='固定配时', kind='rule'),
    dict(id='custom_rl', name='自研模型', kind='rl'),
    dict(id='offline', name='下线模型', kind='rl', enabled=False),
]


def bundle(files, spec, fault=None):
    buffer = BytesIO()
    seed = spec['replay_seed']
    with ZipFile(buffer, 'w') as z:
        z.writestr('manifest.json', json.dumps(dict(job_id='eval_1', replay_seed=seed, begin=spec['begin'],
            end=spec['end'], algorithms=spec['algorithms'], sumo_version='1.26.0',
            elapsed_seconds={key:1.25 for key in spec['algorithms']})))
        for key, name in [('network','network.net.xml'), ('routes','traffic.rou.xml'), ('stops','stops.add.xml')]:
            if key in files:
                z.writestr('scenario/'+name, files[key] + (b' ' if fault=='changed' and key=='routes' else b''))
        if fault == 'escape':
            z.writestr('../danger.txt','file')
        for i, key in enumerate(spec['algorithms']):
            episodes = [dict(seed=seed, completed_vehicles=int((.5+i)*(spec['end']-spec['begin'])), simulation_seconds=spec['end']-spec['begin'],
                ATT=10+j, AWT=2, AQL=3.5, **{'Trip Completion Rate':0.5+i}) for j,seed in enumerate(spec['seeds'])]
            if fault=='rate':
                episodes[0]['Trip Completion Rate']=54.2
            if fault=='seed':
                episodes[-1]['seed']=1000
            if fault=='duplicate':
                episodes.append(episodes[0])
            if fault=='nan':
                episodes[0]['AQL']=float('nan')
            z.writestr(key+'/metrics.json',json.dumps(dict(episodes=episodes)))
            for name in ('traffic','trip'):
                z.writestr(key+'/'+name+'.csv',f'episode,seed\n0,{seed}\n')
            tls=ET.Element('additional')
            for logic in ET.fromstring(files['network']).findall('tlLogic'):
                rec=ET.SubElement(tls,'tlLogic',id=logic.get('id'),programID='recorded',type='static',offset='0')
                phases=logic.findall('phase')
                for duration,phase in zip((8,3,spec['end']-spec['begin']-11),phases):
                    ET.SubElement(rec,'phase',duration=str(duration),state=phase.get('state'))
            if fault=='missing_tls':
                tls.remove(tls[0])
            z.writestr(f'{key}/seed_{seed}/{key}.tls.add.xml',ET.tostring(tls))
            z.writestr(f'{key}/seed_{seed}/{key}.sumocfg','<configuration/>')
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def respond(self, payload, code=200):
        binary=isinstance(payload,bytes)
        body=payload if binary else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header('Content-Type','application/zip' if binary else 'application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path!='/v1/evaluations':
            return self.respond({},404)
        body=self.rfile.read(int(self.headers['Content-Length']))
        parts=BytesParser().parsebytes(('Content-Type: '+self.headers['Content-Type']+'\r\n\r\n').encode()+body)
        data={p.get_param('name',header='content-disposition'):p.get_payload(decode=True) for p in parts.get_payload()}
        self.server.spec=json.loads(data.pop('parameters'))
        self.server.files=data
        self.server.started=time.monotonic()
        self.server.token=self.headers.get('Idempotency-Key')
        if self.server.fault=='slow_submit':
            time.sleep(.25)
        self.respond(dict(job_id='eval_1',status='queued'),202)

    def do_GET(self):
        s=self.server
        if self.path=='/v1/algorithms':
            return self.respond(dict(algorithms=CATALOG+[
                dict(id='greedy',name='贪心控制',kind='rule'),
                dict(id='max_pressure',name='最大压力',kind='rule')]))
        if self.path.startswith('/v1/evaluations/eval_1/events?after='):
            key=s.spec['algorithms'][-1]
            return self.respond(dict(events=[dict(seq=1,kind='seed_completed',algorithm_id=key,
                seed=s.spec['replay_seed'],completed=1,total=1,message=('自研模型' if key=='custom_rl' else '最大压力')+'已完成评测。')], next_seq=1))
        if self.path=='/v1/evaluations/eval_1':
            if s.fault=='failed':
                return self.respond(dict(status='failed',code='scene_incompatible'))
            time.sleep(.025)
            return self.respond(dict(status='running' if s.fault=='wait' or (s.fault=='live' and time.monotonic()-s.started<28) else 'succeeded'))
        if self.path=='/v1/evaluations/eval_1/results':
            return self.respond(bundle(s.files,s.spec,s.fault))
        self.respond({},404)

    def do_DELETE(self):
        self.server.deleted=self.path
        self.respond(dict(status='cancelled'))


@contextmanager
def service(fault=None):
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        server.fault=fault
        server.deleted=None
        server.spec=None
        thread=Thread(target=server.serve_forever,args=(.03,),daemon=True)
        thread.start()
        try:
            with patch.dict(vars(settings),mylight_ssh_enabled=False,mylight_base_url=f'http://127.0.0.1:{server.server_port}',mylight_api_key=''):
                yield server
        finally:
            server.shutdown()
            thread.join()


def draft():
    from backend.agent.signal_report import Draft
    return Draft(chat='本次平均行程时间没有差异。自研模型的完成率为{s2.completion}，每秒到达车辆更多。建议在相同需求下延长时段进行复核。',
                 summary='两种策略的行程时间均值相同，但自研模型的单位时间到达量更高。',
                 comparison=['固定配时为{s1.att}，自研模型为{s2.att}。'],
                 tradeoffs=['自研模型每秒到达更多车辆，完成率为{s2.completion}。'],
                 efficiency=['远程调用用时{total}，包含等待。'],
                 limitations=['行程时间仅覆盖已到达车辆。'],
                 recommendation=['建议改变车流强度后复测。','延长测试时段以检查稳定性。'])
