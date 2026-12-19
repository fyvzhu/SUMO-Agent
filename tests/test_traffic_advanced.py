import hashlib,tempfile,unittest,xml.etree.ElementTree as ET
from pathlib import Path
from helpers import ROOT
from backend.infrastructure.sumo.process_runner import run_process
from backend.infrastructure.sumo.environment import find_binary
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
import test_traffic_skills as traffic_fixtures

class TrafficRegressionTests(unittest.IsolatedAsyncioTestCase):
    csv=traffic_fixtures.TrafficSkillTests.csv;params=traffic_fixtures.TrafficSkillTests.params
    async def asyncSetUp(self):await traffic_fixtures.TrafficSkillTests.asyncSetUp(self)

    async def test_detector_preserves_requested_bus_type(self):
        data={**self.params('detector'),'vehicle_class':'bus'}
        result=await self.runtime.invoke(TRAFFIC_SKILLS['detector'],data,self.root/'bus')
        root=ET.parse(result.artifacts['routes']).getroot();types={v.get('id'):v.get('vClass','passenger') for v in root.findall('vType')}
        self.assertTrue(root.findall('vehicle'))
        self.assertTrue(all(types.get(v.get('type'),'passenger')=='bus' for v in root.findall('vehicle')))

    async def test_detector_keeps_observed_window_instead_of_global_alignment(self):
        data={**self.params('detector'),'end':3600}
        Path(data['input_files']['counts']).write_text(f'edge_id,begin,end,count\n{self.a},600,1800,20\n')
        result=await self.runtime.invoke(TRAFFIC_SKILLS['detector'],data,self.root/'window')
        vehicles=ET.parse(result.artifacts['routes']).getroot().findall('vehicle')
        self.assertTrue(vehicles);self.assertTrue(all(600<=float(v.get('depart'))<1800 for v in vehicles))

    async def test_gps_off_network_final_point_must_not_be_silently_dropped(self):
        data=self.params('gps');path=Path(data['input_files']['gps'])
        path.write_text(path.read_text()+f'car1,59,1000000,1000000\n')
        with self.assertRaisesRegex(ValueError,'轨迹|坐标'):
            await self.runtime.invoke(TRAFFIC_SKILLS['gps'],data,self.root/'gps-bad')

    async def test_gps_direction_uses_whole_trace_when_points_are_equidistant(self):
        data=self.params('gps');rows=[]
        for index,edge in enumerate(self.route):
            a,b=edge.getFromNode().getCoord(),edge.getToNode().getCoord()
            rows.append(['car1',index*5,(a[0]+b[0])/2,(a[1]+b[1])/2])
        data['input_files']['gps']=self.csv('centerline.csv',['vehicle_id','timestamp','lon','lat'],rows)
        result=await self.runtime.invoke(TRAFFIC_SKILLS['gps'],data,self.root/'gps-center')
        self.assertEqual(1,result.metadata['vehicle_count'])

    async def test_two_sensors_on_same_lane_and_window_cannot_be_summed(self):
        data=self.params('detector');data['input_files']['detectors']=self.csv('sensors.csv',
            ['detector_id','edge_id','lane_id','pos_m'],[['d1',self.a,self.a+'_0',20],['d2',self.a,self.a+'_0',50]])
        data['input_files']['counts']=self.csv('sensors-counts.csv',['detector_id','begin','end','count'],[['d1',0,60,5],['d2',0,60,5]])
        with self.assertRaisesRegex(ValueError,'重复|同一|同车道'):
            await self.runtime.invoke(TRAFFIC_SKILLS['detector'],data,self.root/'double-count')

class TrafficAdvancedTests(unittest.IsolatedAsyncioTestCase):
    async def test_dfrouter_accepts_passenger_only_and_truck_only_detector_roads(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);nodes=root/'nodes.xml';edges=root/'edges.xml';source=root/'mixed.net.xml'
            nodes.write_text('<nodes>'+''.join(f'<node id="{kind}{i}" x="{i*200}" y="{offset}"/>'
                for kind,offset in [('p',0),('t',100)] for i in range(3))+'</nodes>')
            edges.write_text('<edges>'+''.join(f'<edge id="{kind}{i}" from="{kind}{i}" to="{kind}{i+1}" numLanes="1" speed="20" allow="{vclass}"/>'
                for kind,vclass in [('p','passenger'),('t','truck')] for i in range(2))+'</edges>')
            await run_process([str(find_binary('netconvert')),'--node-files',str(nodes),'--edge-files',str(edges),'-o',str(source)])
            detectors=root/'detectors.csv';detectors.write_text('detector_id,edge_id,lane_id,pos_m\n'+''.join(f'd{kind}{i},{kind}{i},{kind}{i}_0,100\n' for kind in ('p','t') for i in range(2)))
            counts=root/'counts.csv';counts.write_text('Detector;Time;qPKW;qLKW;vPKW;vLKW\n'+''.join(
                f'd{kind}{i};0;{3 if kind=="p" else 0};{2 if kind=="t" else 0};50;40\n' for kind in ('p','t') for i in range(2)))
            result=await SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60).invoke(TRAFFIC_SKILLS['detector'],
                {'method':'detector','engine':'dfrouter','source_file':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
                 'begin':0,'end':60,'input_files':{'detectors':str(detectors),'counts':str(counts)}},root/'out')
            self.assertEqual(['passenger','truck'],result.metadata['validation']['vehicle_classes'])

    async def test_dfrouter_native_linear_detector_reconstruction(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);nodes=root/'nodes.xml';edges=root/'edges.xml';source=root/'linear.net.xml'
            nodes.write_text('<nodes>'+''.join(f'<node id="n{i}" x="{i*200}" y="0"/>' for i in range(4))+'</nodes>')
            edges.write_text('<edges>'+''.join(f'<edge id="e{i}" from="n{i}" to="n{i+1}" numLanes="1" speed="20"/>' for i in range(3))+'</edges>')
            await run_process([str(find_binary('netconvert')),'--node-files',str(nodes),'--edge-files',str(edges),'-o',str(source)])
            detectors=root/'detectors.csv';detectors.write_text('detector_id,edge_id,lane_id,pos_m\n'+''.join(f'd{i},e{i},e{i}_0,100\n' for i in range(3)))
            counts=root/'counts.csv';counts.write_text('Detector;Time;qPKW;qLKW;vPKW;vLKW\n'+''.join(f'd{i};0;5;2;50;40\n' for i in range(3)))
            result=await SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60).invoke(TRAFFIC_SKILLS['detector'],
                {'method':'detector','engine':'dfrouter','source_file':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
                 'begin':0,'end':60,'input_files':{'detectors':str(detectors),'counts':str(counts)}},root/'out')
            self.assertTrue(result.metadata['validated']);self.assertGreater(result.metadata['vehicle_count'],0)
            self.assertEqual('dfrouter',result.metadata['validation']['engine'])
            self.assertEqual(['passenger','truck'],result.metadata['validation']['vehicle_classes'])
