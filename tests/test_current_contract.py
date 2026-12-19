"""Current SUMO contracts reject retired requests and keep grids independent."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from helpers import ROOT
from backend.skill_runtime.models import RealNetworkParameters
from backend.skill_runtime.runtime import SkillRuntime
from backend.simulation.output_paths import OutputStore
from backend.simulation.resources import owner_key
from backend.simulation.network_operations import NetworkOperations


class CurrentContractTests(unittest.IsolatedAsyncioTestCase):
    def test_retired_area_and_background_parameters_are_rejected(self):
        for parameters in (
            {'area_mode': 'place_radius', 'location': '北京', 'radius_km': 1},
            {'area_mode': 'bbox', 'bbox': [116, 39, 117, 40], 'include_background': True},
            {'area_mode': 'bbox', 'bbox': [116, 39, 117, 40], 'include_background': False},
        ):
            with self.subTest(parameters=parameters), self.assertRaises(ValidationError):
                RealNetworkParameters.model_validate(parameters)

    def test_unbound_old_owner_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = OutputStore(Path(directory))
            owner = owner_key('alice')
            old = Path(directory) / owner / 'old-network'
            old.mkdir(parents=True)
            with self.assertRaises(ValueError):
                store.resolve(owner, 'old-network', str(old))
            current = store.allocate('alice', 'session-a')
            self.assertEqual(current, store.resolve(owner, 'new-network', str(current)))

    def test_manual_background_job_route_is_absent(self):
        from backend.api.app import app
        self.assertFalse(any(path.endswith('/background') for path in app.openapi()['paths']))

    async def test_simplified_skill_never_prepares_or_downloads_background(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('backend.infrastructure.sumo.background.prepare_result_background',
                       AsyncMock(side_effect=AssertionError('grid attempted background'))) as background:
                result = await SkillRuntime(ROOT / 'backend/sumo_skills', timeout_seconds=30).invoke(
                    'simplified-network-generation-skill',
                    {'nx': 3, 'ny': 3, 'road_length_m': 100, 'lanes': 1},
                    Path(directory) / 'grid')
            self.assertTrue(result.metadata['validated'])
            self.assertNotIn('poly', result.artifacts)
            self.assertNotIn('background', result.metadata)

    async def test_only_real_network_lineage_can_prepare_edit_background(self):
        operations = NetworkOperations()
        records = {
            'real': {'parameters': {'network_type': 'real'}},
            'grid': {'parameters': {'network_type': 'simplified'}},
            'real-edit': {'parameters': {'network_type': 'edited', 'parent_network_id': 'real'}},
            'grid-edit': {'parameters': {'network_type': 'edited', 'parent_network_id': 'grid'}},
            'cycle': {'parameters': {'network_type': 'edited', 'parent_network_id': 'cycle'}},
        }
        operations.get_network = AsyncMock(side_effect=lambda owner, identity: records.get(identity))
        for identity, expected in [('real', True), ('real-edit', True), ('grid', False),
                                   ('grid-edit', False), ('cycle', False), ('missing', False)]:
            with self.subTest(identity=identity):
                self.assertEqual(expected, await operations.has_real_network_source('alice', identity))
