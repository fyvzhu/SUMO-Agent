"""Network skill contracts and offline checks against installed SUMO tools."""
import importlib
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.skill_runtime import models
from backend.skill_runtime.loader import load_manifest
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.output import OutputRun
from backend.infrastructure.sumo import real_network as rn
from backend.infrastructure.sumo.validation import NetworkValidationError, validate_network

SKILLS = ROOT / 'backend' / 'sumo_skills'
REAL = 'real-network-generation-skill'
GRID = 'simplified-network-generation-skill'
BOX = [116.39, 39.89, 116.40, 39.90]


class NetworkContractTests(unittest.TestCase):
    def test_competing_manifest_creation_during_reservation_never_overwrites_existing_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            name = 'manifest_20261213_120000_000009.json'
            target = directory / name
            original_open = Path.open
            def competing_writer(path, *args, **kwargs):
                if path.name.endswith('.reserved'):
                    with original_open(target, 'x', encoding='utf-8') as stream:
                        stream.write('other run owns this manifest')
                return original_open(path, *args, **kwargs)
            with patch.object(Path, 'open', competing_writer), self.assertRaises(ValueError):
                run = OutputRun(directory, name, True)
                run.save()
            self.assertEqual('other run owns this manifest', target.read_text(encoding='utf-8'))

    def test_registered_skills_load_frontmatter_without_yaml(self):
        for name in (REAL, GRID):
            manifest = load_manifest(SKILLS, name)
            self.assertIsInstance(manifest.metadata.version, str)
            self.assertFalse((SKILLS / name / 'skill.yaml').exists())
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / REAL
            directory.mkdir()
            source = '---\nname: real-network-generation-skill\ndescription: safe\nmetadata:\n  version: "1.0.0"\n---\nInstructions\n'
            (directory / 'SKILL.md').write_text(source, encoding='utf-8')
            self.assertEqual('1.0.0', load_manifest(Path(temporary), REAL).version)
            (directory / 'SKILL.md').write_text(source.replace('"1.0.0"', '1.0'), encoding='utf-8')
            with self.assertRaises(ValueError):
                load_manifest(Path(temporary), REAL)

    def test_standard_optional_skill_fields_and_minimal_header_are_declarative(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / REAL
            directory.mkdir()
            source = '---\nname: real-network-generation-skill\ndescription: safe\n---\nInstructions\n'
            path = directory / 'SKILL.md'
            path.write_text(source, encoding='utf-8')
            self.assertEqual('1.0.0', load_manifest(Path(temporary), REAL).version)
            path.write_text(source.replace('description: safe', 'description: safe\nlicense: MIT\ncompatibility: SUMO\nallowed-tools: Read\nmetadata:\n  author: Example\n  version: "1.0.0"'), encoding='utf-8')
            self.assertEqual('Example', load_manifest(Path(temporary), REAL).metadata.model_extra['author'])

    def test_taz_extent_has_no_zone_selection_parameter(self):
        from backend.agent.skill_discovery import NETWORK, operations, scope
        spec = operations(NETWORK)['real']['area_mode']['taz_extent']
        _, fields = scope(NETWORK, 'taz_extent', spec)
        self.assertNotIn('zone_ids', fields)
        with self.assertRaises(ValueError):
            models.RealNetworkParameters(area_mode='taz_extent', bbox=BOX, zone_ids=['A'])

    def test_real_modes_consume_bbox_provenance_without_server_paths(self):
        for mode in ('bbox', 'polygon', 'od_extent', 'taz_extent'):
            parsed = models.RealNetworkParameters(area_mode=mode, bbox=BOX,
                **({'upload_id': 'upload-1'} if mode == 'taz_extent' else {}))
            self.assertEqual([], parsed.required_missing())
            self.assertEqual(BOX, parsed.resolved_bbox())
            with self.assertRaises(ValueError):
                models.RealNetworkParameters(area_mode=mode, bbox=BOX, file_path='C:/secret')
        place = models.RealNetworkParameters(area_mode='place_area', location='Test district')
        place.validate_complete()
        resolved = models.RealNetworkParameters(area_mode='place_area', location='Test district', bbox=BOX)
        self.assertEqual(BOX, resolved.resolved_bbox())
        with self.assertRaises(ValueError):
            models.RealNetworkParameters(area_mode='place_area', location='Test', radius_km=1)

    def test_grid_drafts_strict_counts_and_resource_limits(self):
        self.assertTrue(hasattr(models, 'SimplifiedNetworkParameters'))
        model = models.SimplifiedNetworkParameters
        self.assertEqual(['nx', 'ny', 'road_length_m', 'lanes'], model().required_missing())
        model(nx=3, ny=2, road_length_m=100, lanes=2).validate_complete()
        for overrides in ({'nx': True}, {'nx': '3'}, {'nx': 3.0}, {'nx': 1},
                          {'ny': 0}, {'lanes': False}, {'lanes': 0}, {'road_length_m': 0},
                          {'road_length_m': '100'}, {'road_length_m': True}, {'nx': 10000},
                          {'bidirectional': False}, {'speed': 20}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                model.model_validate({'nx': 3, 'ny': 2, 'road_length_m': 100, 'lanes': 2, **overrides})


class NetworkExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_structurally_plausible_network_rejected_when_actual_sumo_cannot_load(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'invalid.net.xml'
            path.write_text('<net><junction id="a"/><junction id="b"/>'
                '<edge id="x" from="a" to="b"><lane speed="10" length="20"/></edge></net>', encoding='utf-8')
            with self.assertRaises(NetworkValidationError) as caught:
                await validate_network(path, ['passenger'])
            self.assertEqual('pass', caught.exception.report['structure']['status'])
            self.assertEqual('fail', caught.exception.report['sumo_load']['status'])
            self.assertIn('log', caught.exception.report['sumo_load'])
            self.assertTrue(caught.exception.report['sumo_load']['error'])

    async def test_disconnected_network_requires_review_and_records_strict_route_failures(self):
        fixture = SKILLS / REAL / 'assets' / 'tiny-valid.net.xml'
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'disconnected.net.xml'
            root = ET.parse(fixture).getroot()
            import copy
            for element in list(root):
                if element.tag not in ('junction', 'edge'):
                    continue
                duplicate = copy.deepcopy(element)
                for child in duplicate.iter():
                    for key in ('id', 'from', 'to', 'incLanes'):
                        if child.get(key):
                            child.set(key, child.get(key) + '_second')
                root.append(duplicate)
            ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)
            report = await validate_network(path, ['passenger'])
            self.assertEqual('review_required', report['status'])
            self.assertEqual(2, report['connectivity']['classes']['passenger']['weak_components'])
            self.assertEqual('pass', report['sumo_load']['status'])
            # Neither isolated edge has a valid predecessor or successor.
            self.assertEqual(2, report['connectivity']['classes']['passenger']['unexpected_count'])
            self.assertEqual(0, report['routeability']['submitted'])
            self.assertEqual(0, report['routeability']['tested'])
            self.assertEqual('review_required', report['routeability']['status'])
            self.assertFalse(report['routeability']['batch_completed'])

    async def test_place_area_uses_nominatim_boundary_not_radius(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200,
            json=[{'lon':'116.4', 'lat':'39.9', 'boundingbox':['39.89','39.90','116.39','116.40']}])) ) as client:
            bbox, metadata = await rn.resolve_place_area(client, 'district')
        self.assertEqual(BOX, bbox)
        self.assertEqual('nominatim_boundingbox', metadata['extent_source'])

    async def test_actual_grid_is_bidirectional_loadable_and_routes_with_manifest_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'grid'
            result = await SkillRuntime(SKILLS).invoke(GRID,
                {'nx':3,'ny':2,'road_length_m':100,'lanes':2}, output)
            self.assertEqual({'manifest.json', result.artifacts['network'].name}, {p.name for p in output.iterdir()})
            root = ET.parse(result.artifacts['network']).getroot()
            edges = [e for e in root.findall('edge') if e.get('function') != 'internal']
            self.assertEqual(34, len(edges))
            pairs = {(e.get('from'), e.get('to')) for e in edges}
            self.assertTrue(all((b,a) in pairs for a,b in pairs))
            self.assertTrue(all(len(e.findall('lane')) == 2 for e in edges))
            report = result.metadata['validation']
            self.assertIn(report['status'],{'pass','review_required'})
            self.assertEqual('pass',report['sumo_load']['status'])
            self.assertEqual('pass',report['structure']['status'])
            self.assertEqual(report['status'], result.metadata['quality_status'])
            self.assertEqual('pass', report['sumo_load']['status'])
            self.assertGreater(report['routeability']['submitted'], 0)
            # Exit-only edges are not suitable origins for arbitrary OD samples.
            # Keep the diagnostic truth and additionally test a real entry->exit route.
            core={f'{column}{row}' for column in 'ABC' for row in range(2)}
            fringe={j.get('id') for j in root.findall('junction') if not j.get('id','').startswith(':')} - core
            self.assertEqual(10,len(fringe))
            entry=next(e for e in edges if e.get('from') in fringe and e.get('to') in core)
            middle=next(e for e in edges if e.get('from')==entry.get('to') and e.get('to') in core)
            exit_edge=next(e for e in edges if e.get('from')==middle.get('to') and e.get('to') in fringe)
            demand=Path(temporary)/'probe.rou.xml';routes=Path(temporary)/'routed.rou.xml'
            demand.write_text(f'<routes><trip id="probe" depart="0" from="{entry.get("id")}" to="{exit_edge.get("id")}"/></routes>',encoding='utf-8')
            import subprocess
            from backend.infrastructure.sumo.environment import find_binary
            checked=subprocess.run([str(find_binary('duarouter')),'--net-file',str(result.artifacts['network']),
                '--route-files',str(demand),'--output-file',str(routes)],capture_output=True)
            self.assertEqual(0,checked.returncode,checked.stderr.decode('utf-8',errors='replace'))
            self.assertIsNotNone(ET.parse(routes).find('.//route'))
            self.assertIn('log', report['sumo_load'])

    async def test_actual_osm_fixture_shared_validation_and_flat_outputs(self):
        fixture = ROOT / 'tests' / 'fixtures' / 'roads.osm.xml'
        with tempfile.TemporaryDirectory() as temporary, patch.object(rn, '_request', AsyncMock(return_value=fixture.read_bytes())):
            output = Path(temporary) / 'real'
            result = await SkillRuntime(SKILLS).invoke(REAL, {'area_mode':'bbox','bbox':BOX}, output)
            self.assertEqual(4, len(list(output.iterdir())))
            self.assertTrue(result.artifacts['poly'].is_file())
            self.assertEqual('pass', result.metadata['validation']['sumo_load']['status'])
            self.assertIn(result.metadata['validation']['status'], ('pass','review_required'))

    async def test_custom_destination_preserves_unrelated_files_and_unique_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / 'keep.txt').write_text('keep', encoding='utf-8')
            result = await SkillRuntime(SKILLS).invoke(GRID,
                {'nx':2,'ny':2,'road_length_m':100,'lanes':1}, output,
                manifest_name='manifest_20261213_120000_000001.json', allow_existing_output=True)
            self.assertEqual('keep', (output / 'keep.txt').read_text(encoding='utf-8'))
            self.assertEqual('20261213_120000_000001', result.metadata['run_stamp'])
            self.assertEqual('manifest_20261213_120000_000001.json', result.artifacts['metadata'].name)
            with self.assertRaises(ValueError):
                await SkillRuntime(SKILLS).invoke(GRID, {'nx':2,'ny':2,'road_length_m':100,'lanes':1}, output,
                    manifest_name='manifest_20261213_120000_000001.json', allow_existing_output=True)


if __name__ == '__main__':
    unittest.main()
