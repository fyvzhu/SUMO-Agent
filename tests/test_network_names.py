"""Name provenance remains explicit rather than inferred from numeric Edge IDs."""
import tempfile
import unittest
from pathlib import Path
from backend.infrastructure.sumo.network_names import preserve_osm_names
from backend.infrastructure.sumo.network_query import NetworkCatalog


class NameRetentionTests(unittest.TestCase):
    def test_chinese_aliases_retained_in_net_without_osm_and_id_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            net=Path(temporary)/'net.xml';osm=Path(temporary)/'osm.xml'
            net.write_text('<net><edge id="technical-42" from="a" to="b"><lane id="technical-42_0" index="0" speed="10" length="20" shape="0,0 20,0"><param key="origId" value="42"/></lane></edge><junction id="a"/><junction id="b"/></net>',encoding='utf-8')
            osm.write_text('<osm><way id="42"><tag k="name" v="Zhongshan Avenue"/><tag k="name:zh" v="中山大道"/><tag k="alt_name" v="中山路;中山大道东"/></way></osm>',encoding='utf-8')
            preserve_osm_names(net,osm)
            catalog=NetworkCatalog(net)
            for name in ('中山大道','中山路','中山大道东','Zhongshan Avenue'):
                self.assertEqual(['technical-42'],catalog.search_roads(name)['edge_ids'])
            self.assertEqual({'technical-42'},set(catalog.edges))


class GeneratedNameTests(unittest.IsolatedAsyncioTestCase):
    async def test_generated_names_survive_edit_without_changing_original(self):
        import hashlib
        import subprocess
        import xml.etree.ElementTree as ET
        from backend.infrastructure.sumo.environment import find_netconvert
        from backend.skill_runtime.runtime import SkillRuntime
        root=Path(__file__).resolve().parents[1]
        runtime=SkillRuntime(root/'backend/sumo_skills',timeout_seconds=60)
        with tempfile.TemporaryDirectory() as temporary:
            directory=Path(temporary);osm=directory/'source.osm.xml';net=directory/'source.net.xml'
            osm.write_text((root/'tests/fixtures/roads.osm.xml').read_text(encoding='utf-8')
                .replace('Offline Road A','人民大道').replace('Offline Road B','和平大道'),encoding='utf-8')
            subprocess.run([str(find_netconvert()),'--osm-files',str(osm),'--output-file',str(net),
                '--keep-edges.by-vclass','passenger','--tls.default-type','static','--no-turnarounds',
                '--output.street-names','true','--output.original-names','true'],check=True,capture_output=True)
            preserve_osm_names(net, osm)
            catalog=NetworkCatalog(net,osm);original=net.read_bytes()
            self.assertGreater(catalog.summary()['named_edge_count'],0)
            ids=catalog.search_roads('人民大道')['edge_ids'];self.assertTrue(ids)
            result=await runtime.invoke('network-edit-skill',{'source_file':str(net),'source_sha256':hashlib.sha256(original).hexdigest(),
                'operation':'set_speed','edge_ids':[ids[0]],'speed_kmh':25},directory/'output')
            self.assertEqual(original,net.read_bytes())
            self.assertEqual('人民大道',NetworkCatalog(result.artifacts['network']).road_details([ids[0]])['matches'][0]['name'])
