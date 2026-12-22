"""Measured demand contracts: congestion, bounded search and cache integrity."""
import json
import tempfile
import unittest
import hashlib
import xml.etree.ElementTree as ET
from pathlib import Path


class LoadMetricTests(unittest.TestCase):
    def test_no_running_observation_cannot_establish_a_light_target(self):
        from backend.infrastructure.sumo.traffic_calibration import read_metrics, classify_load
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/'summary.xml').write_text('<summary><step time="0" running="1" meanSpeed="0" meanSpeedRelative="0" halting="1"/></summary>')
            (root/'statistics.xml').write_text('<statistics><vehicles loaded="1" inserted="1" running="1" waiting="0"/><teleports total="0"/><safety collisions="0"/></statistics>')
            (root/'trips.xml').write_text('<tripinfos/>')
            (root/'queues.xml').write_text('<queue-export/>')
            metrics=read_metrics(root,begin=0,end=10,planned=1)
        self.assertEqual('unobserved',classify_load(metrics))

    def test_a_queued_probe_cannot_be_used_as_its_own_free_flow_reference(self):
        from backend.infrastructure.sumo.traffic_calibration import valid_reference
        self.assertFalse(valid_reference({'inserted':100,'observed_vehicle_samples':100,
            'halting_fraction':.8,'waiting_to_depart':20,'mean_queue_m':500}, 10))
        self.assertTrue(valid_reference({'inserted':10,'observed_vehicle_samples':20,
            'halting_fraction':.02,'waiting_to_depart':0,'mean_queue_m':0}, 10))

    def test_signal_and_turning_free_flow_is_measured_instead_of_assuming_speed_limit(self):
        from backend.infrastructure.sumo.traffic_calibration import normalize_metrics, classify_load
        baseline = {'speed_ratio':.7,'halting_fraction':.2}
        metrics = {'inserted':100,'speed_ratio':.68,'halting_fraction':.22,'mean_queue_m':3}
        normalized = normalize_metrics(metrics, baseline)
        self.assertEqual(.68, normalized['speed_limit_ratio'])
        self.assertAlmostEqual(.9714285714, normalized['speed_ratio'])
        self.assertAlmostEqual(.02, normalized['halting_excess_fraction'])
        self.assertEqual('light', classify_load(normalized))

    def test_native_metrics_distinguish_planned_inserted_completed_and_backlog(self):
        from backend.infrastructure.sumo.traffic_calibration import read_metrics, classify_load
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'summary.xml').write_text('<summary>'
                '<step time="0" running="0" meanSpeed="-1" meanSpeedRelative="-1" halting="0"/>'
                '<step time="30" running="5" meanSpeed="13.5" meanSpeedRelative="0.9" halting="1"/>'
                '<step time="59" running="10" meanSpeed="6" meanSpeedRelative="0.4" halting="5"/>'
                '</summary>')
            (root/'statistics.xml').write_text('<statistics><vehicles loaded="12" inserted="10" running="6" waiting="2"/>'
                '<teleports total="0"/><safety collisions="0"/>'
                '<vehicleTripStatistics departDelayWaiting="90"/></statistics>')
            (root/'trips.xml').write_text('<tripinfos>'
                '<tripinfo depart="0" arrival="30" departDelay="5" timeLoss="10" waitingTime="3"/>'
                '<tripinfo depart="1" arrival="-1" departDelay="15" timeLoss="30" waitingTime="9"/>'
                '</tripinfos>')
            (root/'queues.xml').write_text('<queue-export>'
                '<data timestep="30"><lanes><lane queueing_length="40"/></lanes></data>'
                '<data timestep="59"><lanes><lane queueing_length="80"/></lanes></data>'
                '</queue-export>')
            metrics = read_metrics(root, begin=0, end=60, planned=12)
        self.assertEqual((12, 10, 4, 6, 2), tuple(metrics[k] for k in
            ('planned', 'inserted', 'completed', 'running', 'waiting_to_depart')))
        self.assertAlmostEqual(7.5, metrics['mean_accumulation'])
        self.assertAlmostEqual(229.5, metrics['production_vkm_h'])
        self.assertAlmostEqual(8.5, metrics['mean_speed_mps'])
        self.assertAlmostEqual(0.5666666667, metrics['speed_ratio'])
        self.assertAlmostEqual(0.4, metrics['halting_fraction'])
        self.assertEqual(60, metrics['mean_queue_m'])
        self.assertEqual(10, metrics['mean_depart_delay_s'])
        self.assertEqual(90, metrics['mean_pending_depart_delay_s'])
        self.assertEqual(20, metrics['mean_time_loss_s'])
        self.assertEqual('heavy', classify_load(metrics))

    def test_departure_backlog_alone_does_not_prove_road_congestion(self):
        from backend.infrastructure.sumo.traffic_calibration import classify_load
        metrics = {'inserted':100, 'speed_ratio':0.96, 'halting_fraction':0.01,
                   'mean_queue_m':0, 'waiting_to_depart':10000, 'mean_depart_delay_s':900}
        self.assertEqual('light', classify_load(metrics))
        self.assertEqual('unobserved', classify_load({**metrics, 'inserted':0}))

    def test_capacity_uses_peak_discharge_before_gridlock_not_the_last_probe(self):
        from backend.infrastructure.sumo.traffic_calibration import choose_rates
        probes = [
            {'rate_vph':100, 'metrics':{'throughput_vph':95, 'inserted':100, 'speed_ratio':0.98, 'halting_fraction':0.01, 'mean_queue_m':0}},
            {'rate_vph':500, 'metrics':{'throughput_vph':450, 'inserted':500, 'speed_ratio':0.8, 'halting_fraction':0.08, 'mean_queue_m':10}},
            {'rate_vph':1000, 'metrics':{'throughput_vph':700, 'inserted':800, 'speed_ratio':0.5, 'halting_fraction':0.3, 'mean_queue_m':70}},
            {'rate_vph':4000, 'metrics':{'throughput_vph':100, 'inserted':900, 'speed_ratio':0.1, 'halting_fraction':0.9, 'mean_queue_m':500}},
        ]
        result = choose_rates(probes)
        self.assertEqual(700, result['capacity_vph'])
        self.assertEqual({'light':100, 'medium':500, 'heavy':1000}, result['rates'])


    def test_medium_uses_closest_bounds_when_probes_skip_it(self):
        from backend.infrastructure.sumo.traffic_calibration import random_calibration
        def trial(rate, speed):
            return dict(rate_vph=rate, metrics=dict(inserted=10, speed_ratio=speed,
                        halting_fraction=.2, mean_queue_m=30, halting_excess_fraction=0,
                        mean_accumulation=rate/10, production_vkm_h=rate*speed, throughput_vph=rate))
        samples = [trial(100,1),trial(700,.95),trial(800,.60),trial(800,.98),trial(900,.50)]
        result = random_calibration(samples,20)
        self.assertEqual(900,result['rates']['heavy'])
        self.assertEqual(800,result['rates']['medium'])
        self.assertEqual(70,result['critical_accumulation'])
        sparse = random_calibration([samples[0],samples[1],samples[-1]],20)
        self.assertEqual(800,sparse['rates']['medium'])

    def test_feedback_does_not_publish_last_gridlock_for_missed_medium(self):
        from backend.infrastructure.sumo.traffic_calibration import select_attempt
        def trial(level, speed):
            return dict(achieved_level=level, metrics=dict(speed_ratio=speed))
        attempts = [trial('heavy',.2), trial('light',.87), trial('heavy',.03)]
        self.assertEqual(1,select_attempt(attempts,'medium'))
        self.assertEqual(0,select_attempt(attempts,'heavy'))
        attempts.append(trial('medium',.84))
        self.assertEqual(3,select_attempt(attempts,'medium'))

    def test_higher_rate_keeps_common_route_samples(self):
        from backend.infrastructure.sumo.traffic_calibration import sampled_routes
        from backend.skill_runtime.traffic_models import TrafficParameters
        params = TrafficParameters(method='random',source_file='unused.net.xml',source_sha256='a'*64,
                                   traffic_level='heavy')
        with tempfile.TemporaryDirectory() as temporary:
            def routes(rate):
                target=Path(temporary)/f'{rate}.rou.xml'
                sampled_routes(params, [['a', str(i)] for i in range(20)], rate, target)
                return [r.get('edges') for r in ET.parse(target).iter('route')]
            low, high = routes(50), routes(100)
            self.assertGreater(len(high),len(low))
            self.assertEqual(low,high[:len(low)])

    def test_effective_lane_km_excludes_disconnected_dead_end_and_prohibited_lanes(self):
        from backend.infrastructure.sumo.traffic_calibration import effective_lane_km
        from unittest.mock import Mock
        allowed, prohibited = Mock(), Mock()
        for lane, access in [(allowed,True),(prohibited,False)]:
            lane.getLength.return_value = 100
            lane.allows.return_value = access
        edges = {key:Mock() for key in ('in','link','out','dead','island','internal')}
        for key, edge in edges.items():
            edge.getID.return_value = key
            edge.getLanes.return_value = [allowed,prohibited]
            edge.allows.return_value = True
            edge.isSpecial.return_value = key == 'internal'
            edge.getAllowedOutgoing.return_value = []
        edges['in'].getAllowedOutgoing.return_value = [edges['link'],edges['dead'],edges['internal']]
        edges['link'].getAllowedOutgoing.return_value = [edges['out']]
        edges['internal'].getAllowedOutgoing.return_value = [edges['out']]
        edges['island'].getAllowedOutgoing.return_value = [edges['island']]
        net = Mock()
        net.getEdges.return_value = list(edges.values())
        self.assertAlmostEqual(.3,effective_lane_km(net,'passenger',{'in'},{'out'}))

    def test_random_only_allows_poisson(self):
        from backend.skill_runtime.traffic_models import TrafficRequest
        for mode in ('constant', 'uniform'):
            with self.assertRaisesRegex(ValueError, '泊松'):
                TrafficRequest(method='random', arrival_process=mode)
            with self.assertRaisesRegex(ValueError, '指定起终点'):
                TrafficRequest(method='od_pair', arrival_process=mode)
            self.assertEqual(mode, TrafficRequest(method='turn_ratio', arrival_process=mode).arrival_process)

    def test_random_refines_bracket_and_rechecks_near_transition(self):
        from backend.infrastructure.sumo.traffic_calibration import next_random_probe
        def trial(rate, speed):
            return dict(rate_vph=rate, metrics=dict(inserted=10, speed_ratio=speed,
                        halting_fraction=.2, mean_queue_m=30))
        probes = [trial(900,1), trial(3600,.8), trial(7200,.2)]
        self.assertEqual((5400,False), next_random_probe(probes,40,3))
        self.assertEqual((5400,False), next_random_probe(probes,40,1))
        probes.append(trial(5400,.4))
        self.assertEqual((4500,False), next_random_probe(probes,40,2))
        probes.append(trial(4500,.63))
        self.assertEqual((4500,True), next_random_probe(probes,40,1))


class CalibrationCacheTests(unittest.TestCase):
    def test_actual_poisson_probe_cannot_exceed_vehicle_budget_or_write_partial_demand(self):
        from backend.infrastructure.sumo.traffic_calibration import sampled_routes
        from backend.skill_runtime.traffic_models import TrafficParameters
        parameters=TrafficParameters(method='random',source_file='unused.net.xml',source_sha256='a'*64,
                                     rate_vph=60,begin=0,end=900,seed=42)
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'demand.rou.xml'
            # This seed gives 21 arrivals although the expectation is only 15.
            with self.assertRaisesRegex(ValueError,'预算'):
                sampled_routes(parameters,[['entry','exit']],60,target,max_vehicles=15)
            self.assertFalse(target.exists())

    def test_cache_binds_network_vehicle_tool_options_and_checks_digest(self):
        from backend.infrastructure.sumo.traffic_calibration import cache_key, read_cache, write_cache
        a = cache_key(b'net one', 'passenger', 'SUMO 1', {'horizon':900}, [['a','b']])
        self.assertNotEqual(a, cache_key(b'net two', 'passenger', 'SUMO 1', {'horizon':900}, [['a','b']]))
        self.assertNotEqual(a, cache_key(b'net one', 'bus', 'SUMO 1', {'horizon':900}, [['a','b']]))
        self.assertNotEqual(a, cache_key(b'net one', 'passenger', 'SUMO 2', {'horizon':900}, [['a','b']]))
        self.assertNotEqual(a, cache_key(b'net one', 'passenger', 'SUMO 1', {'horizon':1800}, [['a','b']]))
        self.assertNotEqual(a, cache_key(b'net one', 'passenger', 'SUMO 1', {'horizon':900}, [['a','c']]))
        payload = {'capacity_vph':700, 'rates':{'light':100, 'medium':500, 'heavy':1000},
                   'free_flow_reference':{'speed_ratio':.8,'halting_fraction':.02},
                   'probes':[{'rate_vph':1000,'metrics':{'throughput_vph':700,'inserted':800,
                       'speed_ratio':.5,'halting_fraction':.3,'mean_queue_m':70}}]}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            write_cache(directory, a, payload)
            self.assertEqual(payload, read_cache(directory, a))
            path = directory/(a+'.json')
            broken = json.loads(path.read_text());broken['payload']['rates']['heavy']=999999
            path.write_text(json.dumps(broken))
            self.assertIsNone(read_cache(directory, a))

    def test_structurally_incomplete_cache_is_a_miss_even_with_valid_checksum(self):
        from backend.infrastructure.sumo.traffic_calibration import read_cache, write_cache
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            write_cache(root,'a'*64,{'capacity_vph':700,'rates':{'light':100,'medium':500,'heavy':1000},'probes':[]})
            self.assertIsNone(read_cache(root,'a'*64))


class NativeCalibrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_hourly_heavy_is_measured_and_cached_without_edge_coefficients(self):
        from backend.skill_runtime.runtime import SkillRuntime
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = SkillRuntime(project/'backend/sumo_skills', timeout_seconds=180,
                                   traffic_cache_root=root/'cache')
            grid = await runtime.invoke('simplified-network-generation-skill',
                {'nx':3,'ny':3,'road_length_m':100,'lanes':1}, root/'grid')
            source = grid.artifacts['network']
            data = {'method':'random','traffic_level':'heavy','source_file':str(source),
                    'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}
            from unittest.mock import patch
            from backend.infrastructure.sumo.traffic_calibration import measure
            observed = {}
            async def record_trial(p, routes, *args, **kwargs):
                observed[routes.name] = ET.parse(routes).getroot()
                return await measure(p, routes, *args, **kwargs)
            with patch('backend.infrastructure.sumo.traffic_calibration.measure',record_trial):
                a = await runtime.invoke('traffic-generation-skill', data, root/'first')
            self.assertFalse(list((root/'first').glob('demand-*.rou.xml')))
            b = await runtime.invoke('traffic-generation-skill', data, root/'second')
            report = a.metadata['validation']
            self.assertTrue(report['simulation_executed'])
            self.assertTrue(report['target_met'], report)
            self.assertEqual('heavy', report['achieved_level'])
            self.assertLessEqual(report['load_metrics']['speed_ratio'], .65)
            self.assertGreaterEqual(report['load_metrics']['halting_fraction'], .1)
            self.assertGreater(report['load_metrics']['completed'], 0)
            measured_load = report['load_metrics']
            self.assertGreater(measured_load['inserted'], .5 * measured_load['planned'])
            self.assertGreater(measured_load['speed_ratio'], .15)
            self.assertEqual(measured_load['planned'], measured_load['inserted'] +
                             measured_load['waiting_to_depart'] + measured_load['not_released'])
            calibration = a.metadata['calibration']
            self.assertGreater(calibration['effective_lane_km'], 0)
            self.assertGreater(calibration['peak_production_vkm_h'], 0)
            self.assertGreater(calibration['critical_accumulation'], 0)
            self.assertLessEqual(len(calibration['probes']),runtime.traffic_probe_limit)
            self.assertEqual('hit', b.metadata['validation']['calibration_cache'])
            times = lambda result:[v.get('depart') for v in ET.parse(result.artifacts['routes']).getroot().findall('vehicle')]
            self.assertEqual(times(a), times(b))
            measured = observed['demand-'+str(report['selected_attempt'])+'.rou.xml']
            actual = ET.parse(a.artifacts['routes']).getroot()
            signature = lambda tree:[(v.get('id'),float(v.get('depart')),v.get('departLane'),v.find('route').get('edges'))
                                     for v in tree.findall('vehicle')]
            expected_signature, actual_signature = signature(measured), signature(actual)
            first_difference = next(((a,b) for a,b in zip(expected_signature,actual_signature) if a!=b), None)
            self.assertTrue(expected_signature == actual_signature,
                            'Published vehicles differ from measured demand: '+str(first_difference))
            self.assertEqual(source.read_bytes(), grid.artifacts['network'].read_bytes())


if __name__ == '__main__':
    unittest.main()
