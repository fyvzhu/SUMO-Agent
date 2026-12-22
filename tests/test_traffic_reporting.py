"""Public reports must distinguish achieved load from a requested label."""
import json
from types import SimpleNamespace
import unittest

from backend.simulation.resources import job_view, public_metadata


class TrafficReportingTests(unittest.TestCase):
    def test_projecting_persisted_metadata_preserves_the_public_effect_report(self):
        raw={'method':'random','network_type':'traffic','vehicle_count':10,
            'validation':{'target_level':'heavy','achieved_level':'medium','target_met':False,'rate_vph':1000,
                'simulation_executed':True,'boundary_only':True,
                'load_metrics':{'planned':10,'inserted':8,'completed':5,'speed_ratio':.8}}}
        stored=public_metadata(raw)
        self.assertEqual(stored,public_metadata(stored))

    def test_unmet_target_and_numeric_effect_metrics_are_visible_without_internal_paths(self):
        report = public_metadata({'method':'random','network_type':'traffic','vehicle_count':10,
            'validation':{'target_level':'heavy','achieved_level':'light','target_met':False,'rate_vph':300,
                'load_metrics':{'planned':10,'inserted':4,'completed':3,'running':1,'waiting_to_depart':6,
                    'mean_queue_m':2.5,'mean_speed_mps':11,'mean_pending_depart_delay_s':23,
                    'internal_path':'C:/private','invalid':float('nan')}}})
        self.assertFalse(report['target_met'])
        self.assertEqual('heavy',report['target_level'])
        self.assertEqual('light',report['achieved_level'])
        self.assertEqual(4,report['load_metrics']['inserted'])
        self.assertEqual(23,report['load_metrics']['mean_pending_depart_delay_s'])
        self.assertNotIn('internal_path',report['load_metrics'])
        self.assertNotIn('invalid',report['load_metrics'])
        self.assertNotIn('private',json.dumps(report))

    def test_successful_generation_with_unmet_load_is_not_announced_as_achieved(self):
        row = SimpleNamespace(id='job',network_id='n',request_id='r',status='SUCCESS',
            progress='completed_target_unmet',parameters_json='{"network_type":"traffic","session_id":"a"}',
            error=None,created_at=None,updated_at=None,started_at=None,finished_at=None)
        self.assertEqual('completed_target_unmet',job_view(row)['progress'])
