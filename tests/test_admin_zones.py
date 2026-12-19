"""Administrative boundaries have to be optional and preserve directed connectivity."""
import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

from backend.infrastructure.sumo import admin_zones as zones
from backend.skill_runtime.models import SkillResult
from backend.skill_runtime.traffic_models import TrafficRequest

BOX = [116.399,39.899,116.403,39.903]


def osm_fixture():
    root = ET.Element('osm', version='0.6')
    for i in range(9):
        ET.SubElement(root, 'node', id=str(i+1), version='1',
                      lon=str(116.4+i%3*.001), lat=str(39.9+i//3*.001))
    for i,ids in enumerate(((1,2,3),(4,5,6),(7,8,9),(1,4,7),(2,5,8),(3,6,9))):
        way=ET.SubElement(root,'way',id=str(i+1),version='1')
        for node in ids:
            ET.SubElement(way,'nd',ref=str(node))
        ET.SubElement(way,'tag',k='highway',v='residential')
    for key,lo,hi in [(100,116.399,116.4011),(200,116.4011,116.403)]:
        for i,(x,y) in enumerate([(lo,39.899),(lo,39.903),(hi,39.903),(hi,39.899)]):
            ET.SubElement(root,'node',id=str(key+i),version='1',lon=str(x),lat=str(y))
        way=ET.SubElement(root,'way',id=str(key),version='1')
        for i in (0,1,2,3,0):
            ET.SubElement(way,'nd',ref=str(key+i))
        rel=ET.SubElement(root,'relation',id=str(key),version='1')
        ET.SubElement(rel,'member',type='way',role='outer',ref=str(key))
        for k,v in dict(boundary='administrative',admin_level='8',name='分区'+str(key),type='boundary').items():
            ET.SubElement(rel,'tag',k=k,v=v)
    return ET.tostring(root,encoding='utf-8')


class ZoneTests(unittest.IsolatedAsyncioTestCase):
    def test_multi_ring_and_hole(self):
        nodes = dict(enumerate([(0,0),(5,0),(5,5),(0,5),(1,1),(2,1),(2,2),(1,2)]))
        geo = zones.polygons([[0,1,2],[0,3,2]],[[4,5,6,7,4]],nodes)
        import numpy as np
        self.assertEqual([True,False,False], zones._mask(np.array([3.,1.5,6]),np.array([3.,1.5,0]),geo).tolist())
        with self.assertRaises(ValueError):
            zones.polygons([[0,1,2]],[],nodes)

    def test_reachability(self):
        class Edge:
            def __init__(self, name):self.name = name
            def allows(self,vehicle):return True
            def getID(self):return self.name
            def getAllowedOutgoing(self,vehicle):return follows[self]
        a,b,c,d,e=map(Edge,'abcde')
        follows={a:[b],b:[c],c:[b,d],d:[],e:[]}
        _, src,dst=zones.road_roles(SimpleNamespace(getEdges=lambda:list(follows)),'passenger')
        self.assertEqual({'a','b','c'},src)
        self.assertEqual({'b','c','d'},dst)

    def test_auto_requires_same_net_and_vehicle(self):
        for other,vehicle in [('new','passenger'), ('original','truck')]:
            with self.assertRaises(ValueError):
                TrafficRequest(method='taz_od', network_id=other, vehicle_class=vehicle, inputs={'zones':'admin_original'})

    async def test_output_collision_keeps_original_files(self):
        with tempfile.TemporaryDirectory() as folder:
            net=Path(folder)/'real.net.xml'
            net.write_bytes(b'original')
            stamp='20261217_100000_000000'
            previous=net.parent/('zones_'+stamp+'.zip')
            previous.write_bytes(b'existing')
            result=SkillResult(dict(network=net,osm=net),dict(run_stamp=stamp))
            with patch.object(zones,'build',return_value=({'taz':('.taz.xml',b'xml'),'zones_shp':('.zip',b'zip')},{})):
                after=await zones.prepare_zones(result,SimpleNamespace(background_timeout_seconds=5))
            self.assertEqual('failed',after.metadata['admin_zones']['status'])
            self.assertNotIn('taz',after.artifacts)
            self.assertEqual(b'existing',previous.read_bytes())
            self.assertEqual(b'original',net.read_bytes())
            self.assertEqual({net,previous},set(net.parent.iterdir()))


    async def test_overpass_optional_query_does_not_block_download(self):
        import httpx
        from urllib.parse import parse_qs
        from backend.infrastructure.sumo import real_network
        attempts = []
        def respond(request):
            attempts.append(parse_qs(request.content.decode())['data'][0])
            if len(attempts) == 1:
                return httpx.Response(504)
            return httpx.Response(200,content=osm_fixture())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            data,_ = await real_network._download_osm(client,[116.,39.,117.,40.])
        self.assertEqual(data,osm_fixture())
        self.assertIn('administrative', attempts[0])
        self.assertNotIn('administrative', attempts[1])
        self.assertIn('highway', attempts[1])
        self.assertIn('building', attempts[1])

    async def test_xml_matrix_references(self):
        from backend.infrastructure.sumo.traffic_preflight import preflight, MissingInput
        with tempfile.TemporaryDirectory() as d:
            files = {role:Path(d)/role for role in ('zones','od_matrix')}
            files['zones'].write_text('<tazs><taz id="a"/><taz id="b"/></tazs>')
            req = TrafficRequest(method='taz_od',network_id='test',inputs={'zones':'admin_test','od_matrix':'m'})
            xml='<data><interval begin="0" end="60"><tazRelation from="a" to="b" count="1"/></interval></data>'
            files['od_matrix'].write_text(xml)
            await preflight(req,files,None)
            files['od_matrix'].write_text(xml.replace('to="b"', 'to="x"'))
            with self.assertRaises(MissingInput):
                await preflight(req,files,None)
