"""Quality evidence remains downloadable without CLI commands or local paths."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.simulation.resources import public_metadata


class QualityMetadataTests(unittest.TestCase):
    def test_review_details_preserve_counts_and_sanitized_diagnostics(self):
        raw={'network_type':'real','validated':True,'quality_status':'review_required',
            'validation':{'status':'review_required','statistics':{'nodes':3,'edges':4},
                'connectivity':{'status':'review_required','classes':{'passenger':{'weak_components':2,'strong_components':3,'largest_strong_fraction':0.5}}},
                'sumo_load':{'status':'pass','log':'Loaded D:\\private\\network.net.xml','command':['sumo','--net-file','D:\\private\\network.net.xml']},
                'routeability':{'status':'review_required','submitted':24,'tested':None,'routed':0,'failed':None,'unresolved':24,'batch_completed':False,
                    'count_semantics':'An aborted batch leaves unresolved probes.','log':'Error in /private/probe.xml','command':['duarouter','--password','secret']}}}
        result=public_metadata(raw)
        self.assertIn('validation',result)
        self.assertEqual(2,result['validation']['connectivity']['classes']['passenger']['weak_components'])
        self.assertEqual(24,result['validation']['routeability']['unresolved'])
        self.assertIsNone(result['validation']['routeability']['failed'])
        self.assertNotIn('command',str(result['validation']))
        self.assertNotIn('secret',str(result))
        self.assertNotIn('D:\\private',str(result))
        self.assertNotIn('/private/probe.xml',str(result))
        self.assertEqual(result,public_metadata(result))

    def test_advisory_is_not_failure_or_retry(self):
        from backend.simulation.resources import job_view
        from types import SimpleNamespace
        sample = dict(status='advisory', submitted=24, routed=21, unreachable=3)
        data = public_metadata(dict(quality_status='advisory', validation=dict(status='advisory', routeability=sample)))
        self.assertEqual(sample, data['validation']['routeability'])
        row = SimpleNamespace(id='one', network_id='net', request_id='req', progress='completed',
                              created_at=None, updated_at=None, started_at=None, finished_at=None,
                              status='SUCCESS', error=None, parameters_json='{"network_type":"real"}')
        for status, hint in [('pass','通过必要校验'), ('advisory','通行受限'), ('review_required','需复核')]:
            msg = job_view(row, quality=status)['notification']
            self.assertIn(hint, msg)
            self.assertNotIn('重试', msg)
            self.assertNotIn('失败', msg)

    def test_grid_has_no_osm_attribution(self):
        result=public_metadata({'network_type':'simplified','validated':True,'quality_status':'pass'})
        self.assertNotIn('osm_attribution',result)

    def test_actual_download_source_is_preserved_without_arbitrary_endpoint_text(self):
        self.assertEqual('osm_map', public_metadata({'download_source': 'osm_map'})['download_source'])
        self.assertNotIn('download_source', public_metadata({'download_source': 'private arbitrary text'}))


if __name__=='__main__':unittest.main()
