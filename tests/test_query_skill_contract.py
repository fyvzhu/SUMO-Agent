"""The query Skill has a registered, genuinely read-only execution contract."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.skill_runtime.registry import default_registry
from backend.skill_runtime.runtime import SkillRuntime


class QuerySkillContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_spatial_query_without_road_name_and_detail_pagination(self):
        from test_network_query import NET, LOCATION
        with tempfile.TemporaryDirectory() as temporary:
            source=Path(temporary)/'source.net.xml'
            source.write_text(NET.format(location=LOCATION),encoding='utf-8')
            runtime=SkillRuntime(ROOT/'backend/sumo_skills')
            result=await runtime.invoke('network-query-skill',{'source_file':str(source),
                'operation':'search_roads','center_lon':117.,'center_lat':0.,'radius_m':100.})
            self.assertLess(result.metadata['result']['total'],7)
            result=await runtime.invoke('network-query-skill',{'source_file':str(source),
                'operation':'road_details','edge_ids':['long','42#0'],'limit':1})
            self.assertEqual(2,result.metadata['result']['total'])
            self.assertEqual(1,len(result.metadata['result']['matches']))
    async def test_query_runtime_needs_no_output_directory_and_never_changes_source(self):
        spec = default_registry().get('network-query-skill')
        self.assertTrue(spec.read_only)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'source.net.xml'
            source.write_text('<net><junction id="A" x="0" y="0"/><junction id="B" x="100" y="0"/>'
                '<edge id="e" from="A" to="B" name="中山大道"><lane id="e_0" index="0" '
                'speed="10" length="100" shape="0,0 100,0"/></edge></net>', encoding='utf-8')
            before = source.read_bytes()
            result = await SkillRuntime(ROOT/'backend/sumo_skills').invoke('network-query-skill',
                {'source_file': str(source), 'operation': 'summary'})
            self.assertEqual(1, result.metadata['result']['edge_count'])
            self.assertEqual({}, result.artifacts)
            self.assertEqual(before, source.read_bytes())
            self.assertEqual(['source.net.xml'], [p.name for p in Path(temporary).iterdir()])


if __name__ == '__main__': unittest.main()
