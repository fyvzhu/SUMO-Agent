import unittest

class TrafficContractTests(unittest.TestCase):
    def test_od_pair_requires_exactly_one_quantity(self):
        from backend.skill_runtime.traffic_models import TrafficRequest
        data = dict(method='od_pair',network_id='n')
        self.assertEqual(['origin','destination','vehicle_count'],TrafficRequest(**data).required_missing())
        data.update(origin='a',destination='b')
        for values in (dict(vehicle_count=7),dict(rate_vph=20)):
            request = TrafficRequest(**data,**values)
            self.assertEqual([],request.required_missing())
            self.assertEqual((0,3600),(request.begin,request.end))
        for values in ({},dict(traffic_level='light'),dict(traffic_level='heavy',vehicle_count=10),
                       dict(vehicle_count=2,rate_vph=120)):
            with self.assertRaises(ValueError):
                TrafficRequest(**data,**values).validate_complete()

    def test_edge_od_row_validation(self):
        from backend.infrastructure.sumo.edge_od import read_edge_od
        from backend.skill_runtime.traffic_models import TrafficRequest
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as root:
            path = Path(root)/'test.csv'
            for row in ('a,b,0,60,,', 'a,b,0,60,10,60', 'a,b,-1,60,1,', 'a,b,60,60,1,',
                        'a,b,0,60,1.25,', 'a,b,0,60,,-1','a,b,0,60,,NaN', 'a,b,0,60,0,'):
                with self.subTest(row=row):
                    path.write_text('origin_edge,destination_edge,begin,end,vehicle_count,rate_vph\n'+row,encoding='utf-8-sig')
                    with self.assertRaisesRegex(ValueError, '第2行'):
                        read_edge_od(path,TrafficRequest(method='od_pair'),lambda ref: True)

    def test_edge_od_is_a_separate_input_within_od_pair(self):
        from backend.skill_runtime.traffic_models import TrafficRequest
        data = dict(method='od_pair',network_id='n',inputs={'edge_od':'input_id'})
        TrafficRequest(**data).validate_complete()
        for fields in ({'origin':'a'}, {'via_edge_ids':['b']}, {'vehicle_count':1}, {'rate_vph':300},
                       {'method':'geo_od'}, {'method':'random'}):
            with self.assertRaises(ValueError):
                TrafficRequest(**{**data,**fields}).validate_complete()

    def test_defaults_and_seven_methods(self):
        from backend.skill_runtime.traffic_models import TrafficRequest,TRAFFIC_SKILLS
        request=TrafficRequest(method='random',traffic_level='medium')
        self.assertEqual(3600,request.end);self.assertEqual('poisson',request.arrival_process)
        self.assertEqual(7,len(TRAFFIC_SKILLS))
        self.assertEqual(['network_id'],request.required_missing())

    def test_explicit_json_resource_identifiers_are_preserved_without_intent_rules(self):
        from backend.task.flow.traffic_policy import explicit_resource_bindings
        source='90306947-81d4-4585-9563-867705f7d7c6'
        result=explicit_resource_bindings('请按这些参数生成：'+__import__('json').dumps({'method':'random','network_id':source,'inputs':{'counts':'a'*32}}))
        self.assertEqual(source,result['network_id']);self.assertNotIn('method',result)
        self.assertEqual({},explicit_resource_bindings('使用差不多的编号90306947'))
        self.assertEqual({},explicit_resource_bindings('{"inputs":{"counts":"C:/private.csv"}}'))
