"""Every demand method executes installed SUMO tools on a controlled network."""
import csv,hashlib,tempfile,unittest,xml.etree.ElementTree as ET
from pathlib import Path
from helpers import ROOT
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL, METHOD_LABELS

class TrafficSkillTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.runtime=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=90)
        source=await self.runtime.invoke('simplified-network-generation-skill',{'nx':3,'ny':3,'road_length_m':100,'lanes':1},self.root/'source')
        self.source=source.artifacts['network'];self.original=self.source.read_bytes();self.sha=hashlib.sha256(self.original).hexdigest()
        from backend.infrastructure.sumo.traffic_common import load_sumo_lib
        sumolib=load_sumo_lib(self.runtime)
        self.net=sumolib.net.readNet(str(self.source));entries=[e for e in self.net.getEdges() if e.is_fringe(e._incoming)]
        exits=[e for e in self.net.getEdges() if e.is_fringe(e._outgoing)]
        self.route=next(path for a in entries for b in exits if (path:=self.net.getShortestPath(a,b)[0]) and len(path)>3)
        self.a=self.route[0].getID();self.b=self.route[-1].getID()

    def csv(self,name,fields,rows):
        path=self.root/name
        with path.open('w',encoding='utf-8',newline='') as f:
            writer=csv.writer(f);writer.writerow(fields);writer.writerows(rows)
        return str(path)

    def params(self,method):
        data={'source_file':str(self.source),'source_sha256':self.sha,'method':method,'begin':0,'end':60,'crs':'local_xy'}
        if method=='random':data['vehicle_count']=8
        elif method=='od_pair':data.update(origin=self.a,destination=self.b,vehicle_count=5)
        elif method=='geo_od':
            x,y=self.route[0].getShape()[0];xx,yy=self.route[-1].getShape()[-1]
            data['input_files']={'od_data':self.csv('geo.csv',['origin_lon','origin_lat','destination_lon','destination_lat','begin','end','vehicle_count'],[[x,y,xx,yy,0,60,4]])}
        elif method=='taz_od':
            zones=self.root/'zones.taz.xml';zones.write_text(f'<tazs><taz id="01" edges="{self.a}"/><taz id="02" edges="{self.b}"/></tazs>')
            data['input_files']={'zones':str(zones),'od_matrix':self.csv('od.csv',['origin_zone','destination_zone','begin','end','vehicle_count'],[['01','02',0,60,4]])}
        elif method=='turn_ratio':
            data['input_files']={'inflows':self.csv('inflows.csv',['source_edge','begin','end','vehicle_count'],[[self.a,0,60,5]]),
                'turns':self.csv('turns.csv',['from_edge','to_edge','begin','end','probability'],[[a.getID(),b.getID(),0,60,1] for a,b in zip(self.route,self.route[1:])])}
        elif method=='detector':
            pool=self.root/'pool.rou.xml';pool.write_text('<routes><route id="r" edges="'+' '.join(e.getID() for e in self.route)+'"/></routes>')
            data['input_files']={'counts':self.csv('counts.csv',['edge_id','begin','end','count'],[[self.a,0,60,5]]),'route_pool':str(pool)}
        else:
            rows=[]
            for i,e in enumerate(self.route):
                shape=e.getShape();x,y=shape[len(shape)//2];rows.append(['car1',i*5,x,y])
            data['input_files']={'gps':self.csv('gps.csv',['vehicle_id','timestamp','lon','lat'],rows)}
        return data

    async def test_all_seven_methods_native_and_source_is_immutable(self):
        for method in METHOD_LABELS:
            with self.subTest(method=method):
                result=await self.runtime.invoke(TRAFFIC_SKILL,self.params(method),self.root/method)
                self.assertEqual(result.metadata['skill'], TRAFFIC_SKILL)
                self.assertEqual(result.metadata['method'], method)
                self.assertTrue(result.metadata['validated']);self.assertGreater(result.metadata['vehicle_count'],0)
                self.assertTrue(result.artifacts['routes'].is_file())
                self.assertEqual(self.original,self.source.read_bytes())
                self.assertEqual('pass',result.metadata['validation']['sumo_load'])

    async def test_native_od_number_and_hourly_rate(self):
        for field,quantity,expected in [('vehicle_count',4,4), ('rate_vph',180,5)]:
            data=self.params('od_pair')
            data.pop('vehicle_count')
            via = self.route[1].getID()
            data.update(begin=30,end=130,via_edge_ids=[via],**{field:quantity})
            result=await self.runtime.invoke(TRAFFIC_SKILL,data,self.root/field)
            vehicles=ET.parse(result.artifacts['routes']).findall('vehicle')
            self.assertEqual(expected,len(vehicles))
            self.assertEqual('sumo_flow',result.metadata['arrival_process'])
            self.assertEqual([30+i*100/expected for i in range(expected)],
                             [float(v.get('depart')) for v in vehicles])
            for v in vehicles:
                edges=v.find('route').get('edges').split()
                self.assertEqual((self.a,self.b),(edges[0],edges[-1]))
                self.assertIn(via,edges)
            self.assertNotIn('calibration',result.metadata)

    async def test_random_count_is_exact_and_od_count_remains_exact(self):
        data={**self.params('random'),'vehicle_count':None,'traffic_level':'heavy','end':3600}
        a=await self.runtime.invoke(TRAFFIC_SKILL,data,self.root/'random-a')
        b=await self.runtime.invoke(TRAFFIC_SKILL,data,self.root/'random-b')
        def departures(result):return [v.get('depart') for v in ET.parse(result.artifacts['routes']).getroot().findall('vehicle')]
        self.assertEqual(departures(a),departures(b));self.assertEqual('poisson',a.metadata['arrival_process'])
        self.assertTrue(a.metadata['validation']['boundary_only'])
        options=self.params('random')
        sample=await self.runtime.invoke(TRAFFIC_SKILL,options,self.root/'expected')
        self.assertEqual(8,sample.metadata['validation']['expected_vehicles'])
        self.assertEqual('conditional_poisson',sample.metadata['arrival_process'])
        self.assertEqual(8,len(departures(sample)))
        hourly={**options,'rate_vph':8*3600/(options['end']-options.get('begin',0)),'vehicle_count':None}
        same=await self.runtime.invoke(TRAFFIC_SKILL,hourly,self.root/'hourly')
        self.assertEqual('poisson',same.metadata['arrival_process'])
        self.assertNotEqual(departures(sample),departures(same))
        fixed=await self.runtime.invoke(TRAFFIC_SKILL,self.params('od_pair'),self.root/'exact')
        self.assertEqual(5,fixed.metadata['vehicle_count'])
        for level in ('light','medium','heavy'):
            sample=await self.runtime.invoke(TRAFFIC_SKILL,{**data,'traffic_level':level,'end':60},self.root/('level-'+level))
            self.assertTrue(sample.metadata['validated'])
            self.assertGreaterEqual(sample.metadata['vehicle_count'],0)

    async def test_example_edge_od_completes_in_sumo(self):
        import subprocess
        from backend.infrastructure.sumo.environment import find_binary
        example = ROOT/'backend/sumo_skills/traffic-generation-skill/assets/edge_od.csv'
        params = dict(source_file=str(self.source),source_sha256=self.sha,method='od_pair',
                      input_files={'edge_od':str(example)})
        result = await self.runtime.invoke(TRAFFIC_SKILL,params,self.root/'example')
        info = self.root/'arrivals.xml'
        subprocess.run([find_binary('sumo',self.runtime.sumo_home),'-n',str(self.source),
            '-r',str(result.artifacts['routes']),'--tripinfo-output',str(info),'--end','900',
            '--no-step-log','true','--time-to-teleport','-1'],check=True,timeout=25)
        trips = ET.parse(info).findall('tripinfo')
        self.assertEqual(7,len(trips))
        self.assertEqual(4,sum(t.get('arrivalLane').startswith('C2top2_') for t in trips))
        self.assertEqual(3,sum(t.get('arrivalLane').startswith('C1right1_') for t in trips))

    async def test_edge_csv_mixed_and_unsorted(self):
        fields = ['origin_edge','destination_edge','begin','end','vehicle_count','rate_vph']
        rows = [[self.a,self.b,120,180,4,''],[self.route[1].getID(),self.b,0,60,'',120]]
        path = self.csv('edges.csv', fields, rows)
        params = dict(source_file=str(self.source),source_sha256=self.sha,method='od_pair',input_files={'edge_od':path})
        result = await self.runtime.invoke(TRAFFIC_SKILL,params,self.root/'batch')
        vehicles=ET.parse(result.artifacts['routes']).findall('vehicle')
        self.assertEqual(len(vehicles),6)
        self.assertEqual(6,len({v.get('id') for v in vehicles}))
        self.assertEqual(2,result.metadata['validation']['input_records'])
        self.assertEqual([rows[1][0]]*2+[self.a]*4,[v.find('route').get('edges').split()[0] for v in vehicles])
        self.assertTrue(all(v.find('route').get('edges').split()[-1]==self.b for v in vehicles))
        self.assertTrue(all(0<=float(v.get('depart'))<60 for v in vehicles[:2]))
        self.assertTrue(all(120<=float(v.get('depart'))<180 for v in vehicles[2:]))
        self.csv('edges.csv', fields, rows+[[self.b,self.a,0,60,1,'']])
        with self.assertRaisesRegex(ValueError,'第4行.*不可达'):
            await self.runtime.invoke(TRAFFIC_SKILL,params,self.root/'bad-batch')

    async def test_explicit_od_cannot_be_replaced_by_another_route(self):
        from backend.infrastructure.sumo.network_topology import demand_boundaries
        entries, exits = demand_boundaries(self.net, 'passenger')
        self.assertEqual((len(entries),len(exits)), (12,12))
        self.assertIn(self.a,entries)
        self.assertIn(self.b,exits)
        # Start on an outbound road while providing the exact vehicle count.
        params = dict(self.params('od_pair'),origin=self.b,destination=self.a)
        with self.assertRaisesRegex(ValueError, '不可达'):
            await self.runtime.invoke(TRAFFIC_SKILL,params,self.root/'invalid-od')

    async def test_bad_version_and_bad_data_never_publish_success(self):
        with self.assertRaises(ValueError):
            await self.runtime.invoke(TRAFFIC_SKILL,{**self.params('random'),'source_sha256':'0'*64},self.root/'bad-sha')
        data=self.params('geo_od');Path(data['input_files']['od_data']).write_text('origin_lon,origin_lat\n0,0\n')
        with self.assertRaises(ValueError):await self.runtime.invoke(TRAFFIC_SKILL,data,self.root/'bad-input')
