import tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
from helpers import ROOT
from backend.skill_runtime.models import RealNetworkParameters
from backend.skill_runtime.runtime import SkillRuntime
from backend.infrastructure.sumo import real_network as rn
from backend.infrastructure.sumo import background
from test_network_visualization_background import scene_osm

class MandatoryBackgroundTests(unittest.IsolatedAsyncioTestCase):
    def test_background_is_not_a_user_parameter(self):
        self.assertNotIn('include_background',RealNetworkParameters.model_fields)

    async def test_default_prepares_background_without_changing_road_success(self):
        for failed in (False,True):
            with self.subTest(failed=failed),tempfile.TemporaryDirectory() as directory:
                with patch.object(rn,'_download_osm',AsyncMock(return_value=(scene_osm(),rn.OSM_MAP_ENDPOINT))):
                    context=patch.object(background,'generate_background',AsyncMock(return_value=(None,{'status':'failed','reason':'tool failed'}))) if failed else patch.object(background,'generate_background',wraps=background.generate_background)
                    with context:
                        call=SkillRuntime(ROOT/'backend/sumo_skills',timeout_seconds=60).invoke('real-network-generation-skill',
                            {'area_mode':'bbox','bbox':[116.399,39.899,116.402,39.902]},Path(directory)/'run')
                        result=await call
                        self.assertTrue(result.metadata['validated'])
                        self.assertEqual(not failed,'poly' in result.artifacts)
