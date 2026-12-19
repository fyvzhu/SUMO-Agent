"""File-level contract using native SUMO with two paths and lane restrictions."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.process_runner import run_process
from backend.infrastructure.sumo.traffic_catalog import load_catalog, match_road
from backend.infrastructure.sumo.traffic_edit import edit_demand, preview_edit


BASE = """<routes>
  <vType id="coach" vClass="bus" length="10"/>
  <route id="shared" edges="x a b y"/>
  <vehicle id="v1" depart="0" route="shared"><param key="keep" value="yes"/></vehicle>
  <vehicle id="v2" depart="10"><route edges="x a b y"/></vehicle>
  <vehicle id="v3" depart="20" type="coach"><route edges="x c d y"/></vehicle>
  <vehicle id="v4" depart="12345"><route edges="z"/></vehicle>
</routes>"""


class DemandDomainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.net = self.folder / 'test.net.xml'
        self.source = self.folder / 'test.rou.xml'
        self.source.write_text(BASE, encoding='utf-8')
        self.runtime = SimpleNamespace(sumo_home='', traffic_max_vehicles=100000)
        nodes = self.folder / 'nodes.nod.xml'
        edges = self.folder / 'edges.edg.xml'
        nodes.write_text("""<nodes>
          <node id="0" x="0" y="0"/><node id="1" x="100" y="0"/>
          <node id="2" x="200" y="50"/><node id="3" x="200" y="-50"/>
          <node id="4" x="300" y="0"/><node id="5" x="400" y="0"/>
          <node id="6" x="500" y="0"/></nodes>""")
        edges.write_text("""<edges>
          <edge id="x" from="0" to="1"/>
          <edge id="a" from="1" to="2" name="北路"/><edge id="b" from="2" to="4" name="北路"/>
          <edge id="c" from="1" to="3"/><edge id="d" from="3" to="4"/>
          <edge id="y" from="4" to="5"/>
          <edge id="z" from="5" to="6" numLanes="2" allow="passenger bus">
            <lane index="0" allow="passenger"/></edge>
        </edges>""", encoding='utf-8')
        await run_process([str(find_binary('netconvert')), '-n', str(nodes), '-e', str(edges),
                           '--output.street-names', 'true', '-o', str(self.net)])
        self.catalog = await load_catalog(self.net, self.source, self.runtime)

    async def edit(self, name, **options):
        source = self.source.read_bytes()
        plan = preview_edit(self.catalog, options)
        target = self.folder / (name + '.rou.xml')
        result = await edit_demand(self.catalog, options, target, self.runtime)
        actual = await load_catalog(self.net, target, self.runtime)
        self.assertEqual(result['vehicle_count'], len(actual.vehicles))
        self.assertEqual(plan['vehicle_count'], len(actual.vehicles))
        self.assertEqual(result['before_count'], len(self.catalog.vehicles))
        self.assertEqual(len(set(v.id for v in actual.vehicles)), len(actual.vehicles))
        times = [v.depart for v in actual.vehicles]
        self.assertEqual(times, sorted(times))
        self.assertEqual(source, self.source.read_bytes())
        return actual, result

    async def test_catalog_cache_and_late_failures(self):
        self.assertEqual(match_road(self.catalog, '北路'), {'a', 'b'})
        self.assertEqual(self.catalog.vehicles[0].edges, ('x','a','b','y'))
        self.assertEqual(self.catalog.vehicles[2].vclass, 'bus')
        with patch('backend.infrastructure.sumo.traffic_catalog.run_process', wraps=run_process) as native:
            await load_catalog(self.net, self.source, self.runtime)
            native.assert_not_awaited()
            self.source.write_text(BASE.replace('12345', '12346'))
            await load_catalog(self.net, self.source, self.runtime)
            self.assertEqual(native.await_count, 1)
            self.assertIn('--route-steps', native.call_args.args[0])
            self.net.write_bytes(self.net.read_bytes() + b'\n')
            await load_catalog(self.net, self.source, self.runtime)
            self.assertEqual(native.await_count, 2)
        for change in ('type="absent"', 'type="coach" departLane="0"', 'departLane="5"',
                       'departSpeed="not-a-speed"'):
            self.source.write_text(BASE.replace('id="v4"', 'id="v4" ' + change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                await load_catalog(self.net, self.source, self.runtime)
        for path in ('a z', 'a nonexistent'):
            self.source.write_text(BASE.replace('edges="z"', f'edges="{path}"'))
            with self.subTest(path=path), self.assertRaises(ValueError):
                await load_catalog(self.net, self.source, self.runtime)

    async def test_trip_is_not_an_explicit_route(self):
        trip = '<trip id="t1" depart="12:00:00" from="x" to="y"/>'
        self.source.write_text(BASE.replace('</routes>', trip + '</routes>'))
        catalog = await load_catalog(self.net, self.source, self.runtime)
        vehicle = catalog.vehicles[-1]
        self.assertEqual((vehicle.origin, vehicle.destination, vehicle.depart, vehicle.edges), ('x','y',43200,()))
        with self.assertRaisesRegex(ValueError, 'trip'):
            preview_edit(catalog, dict(operation='scale_local', road='a', factor=2))
        for invalid in (trip.replace('from="x"', 'from="z"'), '<flow id="f" number="3"/>',
                        '<routeDistribution id="r"/>', '<vTypeDistribution id="v"/>'):
            self.source.write_text(BASE.replace('</routes>', invalid + '</routes>'))
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await load_catalog(self.net, self.source, self.runtime)

    async def test_add_and_new_od_have_legal_routes_and_distinct_ids(self):
        added, _ = await self.edit('added', operation='adjust_vehicles', direction='increase', count=10, vehicle_class='truck')
        self.assertEqual(sum(v.vclass == 'truck' for v in added.vehicles), 10)
        self.assertFalse(any('z' in v.edges for v in added.vehicles if v.vclass == 'truck'))
        od, _ = await self.edit('od', operation='adjust_od', direction='increase', count=3, origin='x', destination='y',
                                begin=2, end=8, vehicle_class='bus')
        self.assertEqual(3, sum(2 <= v.depart < 8 for v in od.vehicles if v.vclass == 'bus'))
        self.assertTrue(all(len(v.edges) == 4 for v in od.vehicles if v.vclass == 'bus'))
        with self.assertRaisesRegex(ValueError, '不可达'):
            preview_edit(self.catalog, dict(operation='adjust_od', direction='increase', count=3, origin='z', destination='a', begin=0, end=5, vehicle_class='bus'))
        self.assertEqual(od.root.find('vehicle/param').get('value'), 'yes')

    async def test_od_conditional_poisson_exact_window_and_replay(self):
        options = dict(operation='adjust_od', direction='increase', count=200, origin='x', destination='y',
                       begin=600, end=1800, vehicle_class='bus')
        runs = []
        for seed in [42, 42, 99]:
            updated, result = await self.edit(f'od{len(runs)}', **options, seed=seed)
            buses = [v for v in updated.vehicles if v.id.startswith('edit_')]
            self.assertEqual(200, len(buses))
            self.assertTrue(all((v.origin,v.destination,v.vclass)==('x','y','bus') for v in buses))
            times = [v.depart for v in buses]
            self.assertTrue(all(600 <= t < 1800 for t in times))
            self.assertGreater(len({round(y-x,3) for x,y in zip(times,times[1:])}), 100)
            self.assertIn('条件泊松', result['text'])
            runs.append(times)
        self.assertEqual(runs[0],runs[1])
        self.assertNotEqual(runs[0],runs[2])

    async def test_conditional_poisson_native_trips_complete_and_remove(self):
        from xml.etree import ElementTree as ET
        opts = dict(operation='adjust_od', origin='x', destination='y',
                    begin=600, end=1800, vehicle_class='bus')
        added, _ = await self.edit('full', direction='increase', count=200, **opts)
        self.catalog = added
        reduced, _ = await self.edit('partial', direction='decrease', count=50, **opts)
        for cat, expected in ((added,200),(reduced,150)):
            report = self.folder / f'trips_{expected}.xml'
            await run_process([str(find_binary('sumo')), '-n', str(self.net), '-r', str(cat.demand_file),
                               '--no-step-log', 'true', '--tripinfo-output', str(report), '--end', '13000'])
            trips = ET.parse(report).findall('tripinfo')
            self.assertEqual(expected+4, len(trips))
            buses = [t for t in trips if t.get('id').startswith('edit_')]
            self.assertEqual(expected, len(buses))
            self.assertTrue(all(t.get('vType')=='coach' and t.get('departLane').startswith('x_')
                                and t.get('arrivalLane').startswith('y_') and float(t.get('arrival'))>0
                                for t in buses))

    async def test_remove_filters_class_and_never_substitutes(self):
        opts = dict(operation='adjust_vehicles', direction='decrease', vehicle_class='bus')
        with self.assertRaisesRegex(ValueError, '1 辆'):
            preview_edit(self.catalog, dict(opts,count=2))
        remaining, result = await self.edit('fewer', **opts, count=1)
        self.assertEqual(['v1','v2','v4'],[v.id for v in remaining.vehicles])
        self.assertIn('减少',result['text'])
        _, result = await self.edit('mixed',operation='adjust_vehicles', direction='increase', count=4)
        self.assertIn('乘用车 3 辆', result['text'])
        self.assertIn('公交车 1 辆', result['text'])

    async def test_od_removal_filters_exact_endpoints_class_and_half_open_window(self):
        opts = dict(operation='adjust_od', direction='decrease', origin='x', destination='y',
                    begin=10, end=20, vehicle_class='all', count=1)
        remaining, _ = await self.edit('fewer', **opts)
        self.assertEqual(['v1','v3','v4'],[v.id for v in remaining.vehicles])
        remaining, _ = await self.edit('both_paths', **dict(opts,end=13000,count=2))
        self.assertEqual(['v1','v4'],[v.id for v in remaining.vehicles])
        remaining, _ = await self.edit('bus', **dict(opts,end=25,vehicle_class='bus'))
        self.assertEqual(['v1','v2','v4'],[v.id for v in remaining.vehicles])
        for change in [dict(count=2),dict(destination='b'),dict(origin='a'),dict(vehicle_class='bus'),
                       dict(begin=20),dict(direction='increase'),dict(direction='bad')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                preview_edit(self.catalog,dict(opts,**change))
        for key in ('direction','vehicle_class','begin','end','origin','destination','count'):
            with self.subTest(missing=key),self.assertRaises(ValueError):
                preview_edit(self.catalog,{k:v for k,v in opts.items() if k!=key})

    async def test_scale_samples_reproducibly_and_counts_each_vehicle_once(self):
        options = dict(operation='scale_local', road='北路', factor=1.5)
        local, result = await self.edit('local', **options)
        self.assertEqual((result['matched_count'], result['vehicle_count']), (2, 5))
        self.assertEqual(sum('a' in v.edges for v in local.vehicles), 3)
        repeated, _ = await self.edit('repeat', **options)
        self.assertEqual(local.demand_file.read_bytes(), repeated.demand_file.read_bytes())
        _, result = await self.edit('global', operation='scale_global', factor=0.5)
        self.assertEqual(result['vehicle_count'], 2)
        _, result = await self.edit('all', operation='scale_global', factor=2.25)
        self.assertEqual(result['vehicle_count'], 9)
        _, result = await self.edit('default', operation='adjust_vehicles', direction='increase', count=3)
        self.assertEqual(result['vehicle_count'], 7)
        with self.assertRaisesRegex(ValueError, '预算'):
            preview_edit(self.catalog, dict(operation='scale_global', factor=1e9))
        with self.assertRaisesRegex(ValueError, '预算'):
            preview_edit(self.catalog, dict(operation='adjust_od', direction='increase', origin='x', destination='y', count=100001, begin=0, end=5, vehicle_class='bus'))

    async def test_vehicle_mix_partial_exact_and_respects_fixed_lane(self):
        self.source.write_text(BASE.replace('id="v4"', 'id="v4" departLane="0"'))
        self.catalog = await load_catalog(self.net, self.source, self.runtime)
        mix = [dict(vehicle_class='truck', percentage=50),dict(vehicle_class='bus', percentage=25)]
        updated, result = await self.edit('mix', operation='redistribute_vehicle_mix', vehicle_mix=mix)
        self.assertEqual(result['after_mix'], {'truck':2,'bus':1,'passenger':1})
        self.assertEqual(updated.vehicles[-1].vclass,'passenger')
        signature = lambda cat: [(v.id, v.depart, v.edges) for v in cat.vehicles]
        self.assertEqual(signature(self.catalog), signature(updated))
        _, result = await self.edit('partial', operation='redistribute_vehicle_mix',
                                    vehicle_mix=[dict(vehicle_class='truck', percentage=30)])
        self.assertEqual(result['after_mix'], {'truck':1,'bus':1,'passenger':2})
        with self.assertRaisesRegex(ValueError, '通行'):
            preview_edit(self.catalog, dict(operation='redistribute_vehicle_mix',
                                             vehicle_mix=[dict(vehicle_class='bus', percentage=100)]))
        with self.assertRaisesRegex(ValueError, '100%'):
            preview_edit(self.catalog, dict(operation='redistribute_vehicle_mix', vehicle_mix=[
                dict(vehicle_class='passenger', percentage=60), dict(vehicle_class='bus', percentage=30)]))

    async def test_full_class_must_release_its_vehicle_for_a_feasible_swap(self):
        # Only v2 may become a truck. Its passenger slot must go to v1.
        self.source.write_text("""<routes>
            <vType id="coach" vClass="bus"/>
            <vehicle id="v1" depart="0" type="coach"><route edges="z"/></vehicle>
            <vehicle id="v2" depart="1"><route edges="x a b y"/></vehicle>
        </routes>""")
        self.catalog = await load_catalog(self.net, self.source, self.runtime)
        updated, result = await self.edit('swap', operation='redistribute_vehicle_mix', vehicle_mix=[
            dict(vehicle_class='truck', percentage=50), dict(vehicle_class='passenger', percentage=50)])
        self.assertEqual(result['changed_count'], 2)
        self.assertEqual([v.vclass for v in updated.vehicles], ['passenger', 'truck'])

    async def test_reroute_preserves_od_departures_and_unaffected_named_route(self):
        updated, result = await self.edit('avoid', operation='reroute', road='北路', percentage=50)
        self.assertEqual((result['attempted_count'],result['changed_count'],result['failed_count']), (1,1,0))
        self.assertEqual(sum('c' in v.edges for v in updated.vehicles), 2)
        self.assertEqual(updated.root.find('route').get('edges'), 'x a b y')
        signature = lambda cat: [(v.id, v.depart, v.origin, v.destination) for v in cat.vehicles]
        self.assertEqual(signature(self.catalog), signature(updated))
        with self.assertRaisesRegex(ValueError, '无法绕行 3 辆'):
            preview_edit(self.catalog, dict(operation='reroute', road='x', percentage=100))

    async def test_partial_detour_leaves_blocked_endpoint_unchanged(self):
        self.source.write_text(BASE.replace('edges="z"', 'edges="a b y"'))
        self.catalog = await load_catalog(self.net, self.source, self.runtime)
        _, half = await self.edit('half', operation='reroute', road='a', percentage=50)
        self.assertEqual(half['changed_count'], 2)
        self.assertEqual(half['feasible_count'], 2)
        self.assertEqual(half['failed_count'], 0)
        self.assertIn('起点', half['text'])
        from backend.api.router.netedit import route_selections
        self.assertEqual(route_selections(half, 0), [set('xaby'),set('xcdy')])
        self.assertEqual(route_selections(half, 1), [set('aby')])
        self.assertEqual([g['count'] for g in half['route_view']['groups']], [2,1])
        with self.assertRaises(ValueError):
            route_selections(half, -1)
        with self.assertRaisesRegex(ValueError, '路线计划已变化'):
            preview_edit(self.catalog, dict(operation='reroute',road='a',percentage=33,
                                            route_plan_sha256=half['route_plan_sha256']))
        updated, result = await self.edit('partial', operation='reroute', road='a', percentage=100)
        self.assertIn('66.67%', result['text'])
        self.assertEqual((result['attempted_count'],result['changed_count'],result['failed_count']), (3,2,1))
        self.assertEqual(updated.vehicles[-1].edges, ('a', 'b', 'y'))
        self.assertTrue(all(v.edges == ('x','c','d','y') for v in updated.vehicles[:-1]))

    async def test_new_departures_do_not_reorder_unrelated_persons(self):
        person = '<person id="walker" depart="00:00:05"><walk edges="x a b y"/></person>'
        self.source.write_text(BASE.replace('<vehicle id="v2"', person + '<vehicle id="v2"'))
        self.catalog = await load_catalog(self.net, self.source, self.runtime)
        updated, _ = await self.edit('walker', operation='adjust_od', direction='increase', origin='x', destination='y',
                                     begin=2, end=10, count=2, vehicle_class='passenger')
        times = [5 if e.tag=='person' else float(e.get('depart')) for e in updated.root if 'depart' in e.attrib]
        self.assertEqual(sorted(times), times)
        self.assertEqual(7, len(times))
        self.assertEqual(updated.root.find('person/walk').get('edges'), 'x a b y')

    async def test_original_and_stale_input_are_protected(self):
        options = dict(operation='adjust_vehicles', direction='increase', count=1)
        with self.assertRaises((FileExistsError,ValueError)):
            await edit_demand(self.catalog, options, self.source, self.runtime)
        self.assertEqual(BASE, self.source.read_text(encoding='utf-8'))
        self.source.write_text(BASE.replace('12345', '12346'))
        with self.assertRaises(ValueError):
            await edit_demand(self.catalog, options, self.folder/'stale.rou.xml', self.runtime)
