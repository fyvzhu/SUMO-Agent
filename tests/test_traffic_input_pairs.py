"""Cross-file validation on SUMO's native formats and alternate GIS inputs."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from backend.infrastructure.sumo.traffic_preflight import MissingInput, preflight
from backend.skill_runtime.traffic_models import TrafficRequest
from test_upload_store import encoded, polygon, shapefile_zip


class InputPairChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.catalog = SimpleNamespace(
            _inverse=object(), edges={'a': {}, 'b': {}, 'c': {}},
            root=ET.fromstring('<net><connection from="a" to="b"/><connection from="b" to="c"/></net>'),
        )

    async def check(self, method, *, error=None, engine='route_sampler', **parts):
        paths = {}
        for role, data in parts.items():
            paths[role] = self.root / role
            paths[role].write_bytes(data)
        request = TrafficRequest(network_id='net', method=method, engine=engine, inputs={k:k for k in parts})
        if error:
            with self.assertRaises(MissingInput) as caught:
                await preflight(request, paths, self.catalog)
            self.assertEqual(error, caught.exception.role)
        else:
            await preflight(request, paths, self.catalog)

    async def test_native_detector_keys(self):
        detectors = b'<detectors><detectorDefinition id="D01" lane="a_0" pos="1"/></detectors>'
        counts = b'Detector;Time;qPKW;qLKW;vPKW;vLKW\nD01;0;5;0;30;0\n'
        await self.check('detector', engine='dfrouter', counts=counts, detectors=detectors)
        await self.check('detector', engine='dfrouter', counts=counts.replace(b'D01',b'D02'),
                         detectors=detectors, error='detectors')

    async def test_downstream_xml_turn_need_not_start_at_inflow(self):
        inflows = b'source_edge,begin,end,vehicle_count\na,0,60,3\n'
        turns = (b'<turns><interval begin="0" end="60"><edgeRelation from="b" to="c" probability="1"/>'
                 b'</interval></turns>')
        await self.check('turn_ratio', inflows=inflows, turns=turns)
        await self.check('turn_ratio', inflows=inflows, turns=turns.replace(b'to="c"',b'to="a"'), error='turns')
        await self.check('turn_ratio', inflows=inflows.replace(b'a,0', b'd,0'), turns=turns, error='inflows')

    async def test_gis_and_xml_matrix_ids(self):
        geo = encoded(dict(type='Feature', properties={'zone_id':'001'}, geometry=polygon()))
        for zone, key in [(geo, '001'), (shapefile_zip(), 'east')]:
            with self.subTest(key=key):
                matrix = (f'<data><interval begin="0" end="60"><tazRelation from="{key}" to="{key}" count="3"/>'
                          '</interval></data>').encode()
                await self.check('taz_od', zones=zone, od_matrix=matrix)
                await self.check('taz_od', zones=zone, od_matrix=matrix.replace(key.encode(),b'1'), error='od_matrix')
