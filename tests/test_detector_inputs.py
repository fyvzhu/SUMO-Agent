"""Detector sampling and data collection regression tests."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import test_traffic_skills as fixtures
from backend.agent.tools.traffic_generation import ask_input
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL


def prompt(method,role,**slots):
    task=SimpleNamespace(slots=dict(method=method,**slots))
    ask_input(task,role)
    return task.interaction


class InputTests(unittest.TestCase):
    def test_counts(self):
        result=prompt('detector','counts')
        self.assertEqual('', result['text'])
        data = result['details']
        for token in ('edge_id,begin,end,count', 'detector_id,begin,end,count', '秒', '非负整数'):
            self.assertIn(token, data['formats']['counts'])
        self.assertIn('detectors', data['formats'])
        self.assertNotIn('detectors', data['required'])
        self.assertIn('route_pool', result['roles'])

    def test_dfrouter(self):
        result = prompt('detector', 'counts', engine='dfrouter')
        data = result['details']
        self.assertIn('Detector;Time;qPKW;qLKW;vPKW;vLKW', data['formats']['counts'])
        self.assertIn('分钟', data['formats']['counts'])
        self.assertIn('detectors', data['required'])
        self.assertNotIn('route_pool', result['roles'])

    def test_mapping(self):
        result = prompt('detector', 'detectors', inputs={'counts':'file1'})
        self.assertIn('detector_id,edge_id,lane_id,pos_m', result['details']['formats']['detectors'])
        self.assertIn('米', result['constraint'])
        self.assertNotIn('counts', result['roles'])

    def test_counts_only_when_mapping_is_supplied(self):
        result = prompt('detector', 'counts', inputs={'detectors':'file1'})
        self.assertIn('detector_id,begin,end,count', result['constraint'])
        self.assertNotIn('edge_id', result['constraint'])
        self.assertNotIn('detectors', result['roles'])

    def test_missing_route_notification(self):
        from backend.simulation.resources import job_view
        row=SimpleNamespace(id='1', network_id='net', request_id='req',status='FAILED',progress='failed',
                            parameters_json='{"network_type":"traffic","method":"detector"}',
                            created_at=None,updated_at=None,started_at=None,finished_at=None,
                            error='ValueError: 候选路线池未覆盖 1 条正流量道路（-123#0），请补充候选路线。')
        notification=str(job_view(row)['diagnosis'])
        self.assertIn('-123#0',notification)
        self.assertIn('.rou.xml',notification)
        row.error='ValueError: internal details'
        self.assertNotIn('internal details',str(job_view(row)['diagnosis']))

    def test_gps(self):
        text=prompt('gps','gps')['details']['formats']['gps']
        for token in ('vehicle_id,timestamp,lon,lat','经度','纬度','至少两个','秒','WGS84','time_origin','时区'):
            self.assertIn(token,text)
        local=prompt('gps','gps',crs='local_xy')['details']['formats']['gps']
        self.assertIn('米',local)
        self.assertNotIn('WGS84',local)


class DetectorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.TrafficSkillTests.asyncSetUp(self)

    def params(self):
        return dict(method='detector',source_file=str(self.source),source_sha256=self.sha,begin=0,end=60,
                    input_files={'counts':self.csv('counts.csv',['edge_id','begin','end','count'],[[self.a,0,60,10]])})

    csv=fixtures.TrafficSkillTests.csv

    async def test_missing_mapping_guidance_and_upload(self):
        from backend.infrastructure.sumo.traffic_preflight import preflight, MissingInput
        from backend.skill_runtime.traffic_models import TrafficRequest
        from backend.uploads.traffic_inputs import identify_roles
        from pathlib import Path
        counts=self.csv('sensors.csv',['detector_id','begin','end','count'],[['D01',0,60,12]])
        mapping=self.csv('mapping.csv',['detector_id','edge_id','lane_id','pos_m'],[['D01',self.a,self.a+'_0',20]])
        request=TrafficRequest(method='detector',network_id='net',inputs={'counts':'file1'})
        task=SimpleNamespace(slots=request.model_dump())
        with self.assertRaises(MissingInput) as error:
            await preflight(request,{'counts':counts},None)
        ask_input(task,error.exception.role,str(error.exception))
        self.assertIn('pos_m',task.interaction['details']['formats']['detectors'])
        self.assertNotIn('counts',task.interaction['roles'])
        parts=[(Path(p).read_bytes(),Path(p).name) for p in (mapping,counts)]
        self.assertEqual(['detectors','counts'],identify_roles(parts,prompt('detector','counts')['roles']))
        args=self.params()
        args['input_files']={'counts':counts,'detectors':mapping}
        result=await self.runtime.invoke(TRAFFIC_SKILL,args,self.root/'mapped')
        self.assertEqual(12,result.metadata['vehicle_count'])

    async def test_automatic_pool_missing_edge(self):
        other=next(e for e in self.net.getEdges() if e.getID()!=self.a and e.getAllowedOutgoing('passenger'))
        out=next(iter(other.getAllowedOutgoing('passenger')))
        with patch('backend.infrastructure.sumo.traffic_detector.random_pool',return_value=[[other.getID(),out.getID()]]):
            result=await self.runtime.invoke(TRAFFIC_SKILL,self.params(),self.root/'auto')
        vehicles=ET.parse(result.artifacts['routes']).findall('vehicle')
        self.assertEqual(10,len(vehicles))
        for vehicle in vehicles:
            edges=vehicle.find('route').get('edges').split()
            self.assertIn(self.a,edges)
            self.assertGreater(len(edges),1)

    async def test_detour_is_not_shortened_after_sampling(self):
        # A valid, non-shortest path must retain its intermediate detector.
        shortest=set(self.route)
        for edge in self.net.getEdges():
            if edge in shortest:
                continue
            before=self.net.getShortestPath(self.route[0],edge)[0]
            after=self.net.getShortestPath(edge,self.route[-1])[0]
            if before and after and set(before[:-1]).isdisjoint(after):
                break
        else:
            self.fail('no detour in grid')
        path=[e.getID() for e in (*before[:-1],*after)]
        pool=self.root/'detour.rou.xml'
        pool.write_text('<routes><route id="detour" edges="'+' '.join(path)+'"/></routes>')
        args=self.params()
        args['input_files']={'route_pool':str(pool),'counts':self.csv('detour.csv',
            ['edge_id','begin','end','count'],[[edge.getID(),0,60,100]])}
        result=await self.runtime.invoke(TRAFFIC_SKILL,args,self.root/'detour')
        routes=ET.parse(result.artifacts['routes']).findall('vehicle/route')
        self.assertEqual(100,len(routes))
        self.assertTrue(all(route.get('edges').split()==path for route in routes))

    async def test_manual_pool_is_never_silently_augmented(self):
        args=self.params()
        path=self.root/'test.rou.xml'
        path.write_text(f'<routes><route id="r" edges="{self.b}"/></routes>')
        args['input_files']['route_pool']=str(path)
        with self.assertRaisesRegex(ValueError,'未覆盖.*'+self.a):
            await self.runtime.invoke(TRAFFIC_SKILL,args,self.root/'manual')
