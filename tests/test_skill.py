import asyncio
import contextlib
import importlib.util
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(ROOT))

from backend.infrastructure.sumo import real_network as rn
from backend.infrastructure.sumo.environment import find_netconvert
from backend.infrastructure.sumo.process_runner import run_process
from backend.infrastructure.sumo.validation import inspect_network
from backend.skill_runtime.loader import load_manifest
from backend.skill_runtime.models import RealNetworkParameters
from backend.skill_runtime.runtime import SkillRuntime

SKILL = "real-network-generation-skill"
FIXTURE = Path(__file__).parent / "fixtures" / "roads.osm.xml"
PARAMETERS = {"area_mode": "coordinate_radius", "center_lon": 116.4,
              "center_lat": 39.9, "radius_km": 0.5}
VALID_NET = (BACKEND / 'sumo_skills' / SKILL / 'assets' / 'tiny-valid.net.xml').read_text(encoding='utf-8')


class ParameterTests(unittest.TestCase):
    def test_complete_modes_and_integer_numbers(self):
        cases = [PARAMETERS, {"area_mode": "place_area", "location": "北京", "bbox": [116.39, 39.89, 116.41, 39.91]},
                 {"area_mode": "bbox", "bbox": [116.39, 39.89, 116.41, 39.91]}]
        for raw in cases:
            with self.subTest(raw=raw):
                parsed = RealNetworkParameters.model_validate(raw)
                parsed.validate_complete()
                self.assertEqual([], parsed.required_missing())
                self.assertEqual(4, len(parsed.resolved_bbox()))

    def test_drafts_remain_valid_until_execution(self):
        for raw, missing in [({}, ["bbox"]),
                             ({"area_mode": "place_area"}, ["location"]),
                             ({"area_mode": "coordinate_radius", "center_lon": 116},
                              ["center_lat", "radius_km"]),
                             ({"area_mode": "bbox"}, ["bbox"])]:
            with self.subTest(raw=raw):
                parsed = RealNetworkParameters.model_validate(raw)
                self.assertEqual(missing, parsed.required_missing())
                with self.assertRaisesRegex(ValueError, "缺少参数"):
                    parsed.validate_complete()

    def test_numeric_fields_reject_booleans_and_strings(self):
        for field in ("radius_km", "center_lon", "center_lat"):
            for value in (True, False, "0.5"):
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    RealNetworkParameters.model_validate({**PARAMETERS, field: value})
        for value, box in ((True, [True, 0, 1.01, 0.01]),
                           (False, [False, 0, 0.01, 0.01]),
                           ("116.39", ["116.39", 39.89, 116.41, 39.91])):
            with self.subTest(bbox=value), self.assertRaises(ValidationError):
                RealNetworkParameters(area_mode="bbox", bbox=box)

    def test_pedestrian_flag_requires_json_boolean(self):
        for value in ("false", "true", 0, 1, None, [], {}):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                RealNetworkParameters(**PARAMETERS, include_pedestrians=value)
        for value in (False, True):
            self.assertIs(value, RealNetworkParameters(**PARAMETERS, include_pedestrians=value).include_pedestrians)

    def test_bounds_conflicts_names_and_unknown_fields(self):
        cases = [{"radius_km": x} for x in (0, -1, math.inf, math.nan)]
        cases += [{"center_lon": 181}, {"center_lat": 90}, {"location": "北京"}, {"area_mode": "place_radius"},
                  {"bbox": [0, 0, 1, 1]}, {"unknown": 1}, {"vehicle_classes": []},
                  {"vehicle_classes": ["hovercraft"]}, {"tls_type": "invalid"}]
        cases += [{"network_name": x} for x in ("../escape", "a.xml", "CON", "LPT1")]
        for overrides in cases:
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                RealNetworkParameters.model_validate({**PARAMETERS, **overrides})
        for box in ([1, 1, 0, 0], [179, 0, -179, 1],
                    [0, 0, 0, 1], [0, 0, 1], [0, 0, math.nan, 1]):
            with self.subTest(box=box), self.assertRaises(ValidationError):
                RealNetworkParameters(area_mode="bbox", bbox=box)

    def test_radius_geography_and_complete_coordinate_constraints(self):
        parsed = RealNetworkParameters(**PARAMETERS)
        west, south, east, north = parsed.resolved_bbox()
        self.assertAlmostEqual(39.9, (north + south) / 2)
        self.assertAlmostEqual(116.4, (east + west) / 2)
        self.assertAlmostEqual(1, math.radians(north - south) * 6371.0088)
        for overrides in ({"center_lon": 179.999, "radius_km": 1},
                          {"center_lat": 89.999, "radius_km": 1}):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                RealNetworkParameters.model_validate({**PARAMETERS, **overrides})


class EnvironmentTests(unittest.TestCase):
    def test_discovery_requires_configuration_or_environment(self):
        with patch.dict(os.environ, {}, clear=True), patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "找不到 netconvert"):
                find_netconvert()

    def test_explicit_binary_home_path_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binaries = []
            for name in ("explicit", "configured-home", "path", "env-home"):
                binary = root / name / "bin" / "netconvert.exe"
                binary.parent.mkdir(parents=True)
                binary.touch()
                binaries.append(binary.resolve())
            explicit, configured, on_path, environment = binaries
            with patch.dict(os.environ, {"SUMO_HOME": str(environment.parent.parent)}, clear=True), \
                    patch("shutil.which", return_value=str(on_path)):
                self.assertEqual(explicit, find_netconvert(str(explicit)))
                self.assertEqual(configured, find_netconvert(sumo_home=str(configured.parent.parent)))
                self.assertEqual(on_path, find_netconvert())
                with patch("shutil.which", return_value=None):
                    self.assertEqual(environment, find_netconvert())
                with self.assertRaisesRegex(RuntimeError, "找不到 netconvert"):
                    find_netconvert(str(root / "missing.exe"))


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / SKILL
        self.directory.mkdir()
        self.manifest = self.directory / "SKILL.md"
        self.source = (BACKEND / "sumo_skills" / SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.manifest.write_text(self.source, encoding="utf-8")

    def test_registered_manifest_and_unknown_skill(self):
        self.assertEqual("builtin:real-network-generation-skill", load_manifest(self.root, SKILL).entrypoint)
        for name in ("../real-network-generation-skill", "other", "/tmp/escape"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "未注册"):
                load_manifest(self.root, name)

    def test_invalid_manifest_and_unregistered_entrypoint(self):
        for source in ("[invalid", self.source.replace('metadata:', 'entrypoint: python:os.system\nmetadata:'),
                       self.source.replace('version: "1.0.0"', 'version: "9.0.0"'),
                       "x" * 16385):
            with self.subTest(source=source[:60]):
                self.manifest.write_text(source, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_manifest(self.root, SKILL)

    def test_resolved_directory_and_manifest_cannot_escape_root(self):
        original = Path.resolve
        for escaped in (self.directory, self.manifest):
            def resolve(path, *args, **kwargs):
                if path == escaped:
                    return self.root.parent / "outside" / path.name
                return original(path, *args, **kwargs)
            with self.subTest(escaped=escaped), patch.object(Path, "resolve", resolve):
                with self.assertRaisesRegex(ValueError, "逃逸"):
                    load_manifest(self.root, SKILL)


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_nearby_road_center_resolution_keeps_ambiguity_and_coordinate_checks(self):
        records = [{'lon': '0', 'lat': '0', 'display_name': '查询中心'}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=records))) as client:
            lon, lat, metadata = await rn.resolve_place_center(client, '查询中心')
        self.assertEqual((0, 0), (lon, lat))
        self.assertEqual('查询中心', metadata['display_name'])
        for records, error in (([{'lon': '1', 'lat': '2', 'display_name': name} for name in ('甲', '乙')], ValueError),
                               ([{'lon': 'nan', 'lat': '1'}], RuntimeError),
                               ([{'lon': '1', 'lat': '91'}], RuntimeError)):
            with self.subTest(records=records):
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                        lambda request: httpx.Response(200, json=records))) as client:
                    with self.assertRaises(error):
                        await rn.resolve_place_center(client, '附近道路参考地点')

    async def test_place_area_unique_candidate_uses_validated_boundingbox(self):
        def respond(request):
            self.assertEqual(rn.NOMINATIM, str(request.url).split("?")[0])
            self.assertEqual("5", request.url.params["limit"])
            return httpx.Response(200, json=[{"boundingbox": ["39.89", "39.91", "116.39", "116.41"], "display_name": "北京"}])
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            box, metadata = await rn.resolve_place_area(client, "北京")
        self.assertEqual([116.39, 39.89, 116.41, 39.91], box)
        self.assertEqual("北京", metadata["display_name"])

    async def test_place_area_multiple_candidates_requires_disambiguation(self):
        records = [{"boundingbox": ["1", "2", "3", "4"], "display_name": name} for name in ("甲市", "乙市")]
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=records))) as client:
            with self.assertRaisesRegex(ValueError, "多个候选.*甲市.*乙市"):
                await rn.resolve_place_area(client, "同名地点")

    async def test_place_area_empty_invalid_and_out_of_range(self):
        for records, error in (([], ValueError), ({}, RuntimeError),
                               ([{"boundingbox": ["0", "1", "nan", "2"]}], ValueError),
                               ([{"boundingbox": ["90", "91", "1", "2"]}], ValueError),
                               ([{"display_name": "缺少边界"}], ValueError)):
            with self.subTest(records=records), patch.object(rn.asyncio, "sleep", new_callable=AsyncMock):
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                        lambda request: httpx.Response(200, json=records))) as client:
                    with self.assertRaises(error):
                        await rn.resolve_place_area(client, "地点")

    async def test_download_retries_fixed_endpoints_without_live_http(self):
        urls = []
        def respond(request):
            if request.method=='GET':return httpx.Response(503)
            urls.append(str(request.url))
            self.assertEqual("POST", request.method)
            self.assertIn(b"highway", request.content)
            return httpx.Response(503) if len(urls) <= 3 else httpx.Response(200, content=FIXTURE.read_bytes())
        with patch.object(rn.asyncio, "sleep", new_callable=AsyncMock),patch.object(rn,'_map_eligible',return_value=False):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                data, endpoint = await rn._download_osm(client, [116.39,39.90,116.41,39.92])
        self.assertEqual(FIXTURE.read_bytes(), data)
        self.assertEqual(rn.OVERPASS_ENDPOINTS[1], endpoint)
        self.assertEqual(list(rn.OVERPASS_ENDPOINTS) * 2, urls)

    async def test_empty_malformed_or_nonroad_osm_never_succeeds(self):
        bad = (b"", b"<osm", b"<osm/>", b"<html/>", b'<osm><remark>timeout</remark></osm>',
               b'<osm><node id="1"/><way id="2"><nd ref="1"/></way></osm>',
               b'<!DOCTYPE osm [<!ENTITY x "bad">]><osm>&x;</osm>')
        for data in bad:
            with self.subTest(data=data), patch.object(rn, "_request", AsyncMock(return_value=data)) as request, \
                    patch.object(rn.asyncio, "sleep", new_callable=AsyncMock):
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                        lambda request: self.fail("unexpected HTTP"))) as client:
                    with self.assertRaisesRegex(RuntimeError, "下载 OSM 失败"):
                        await rn._download_osm(client, [0, 0, 0.01, 0.01])
                self.assertEqual(9, request.await_count)

    async def test_response_size_status_and_http_timeout_are_rejected(self):
        responses = [httpx.Response(200, content=b"12345"),
                     httpx.Response(200, content=b"ok", headers={"content-length": "10"}),
                     httpx.Response(500)]
        for response in responses:
            with self.subTest(status=response.status_code, headers=response.headers):
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
                    with self.assertRaises((RuntimeError, httpx.HTTPStatusError)):
                        await rn._request(client, "GET", rn.NOMINATIM, 4)
        def timeout(request):
            raise httpx.ReadTimeout("offline timeout", request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            with self.assertRaises(httpx.ReadTimeout):
                await rn._request(client, "GET", rn.NOMINATIM, 4)


class ApiParameterTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_json_body_preserves_strict_types_and_drafts(self):
        from fastapi import FastAPI

        app = FastAPI()
        @app.post("/parameters")
        async def parse_parameters(parameters: RealNetworkParameters):
            return parameters.model_dump(mode="json")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for raw in ({**PARAMETERS, "radius_km": True}, {**PARAMETERS, "center_lon": False},
                        {**PARAMETERS, "center_lat": True}, {**PARAMETERS, "include_pedestrians": "false"},
                        {"area_mode": "bbox", "bbox": [False, 0, 0.01, 0.01]}):
                with self.subTest(raw=raw):
                    response = await client.post("/parameters", json=raw)
                    self.assertEqual(422, response.status_code, response.text)
            response = await client.post("/parameters", json={**PARAMETERS, "include_pedestrians": False})
            self.assertEqual(200, response.status_code)
            self.assertIs(False, response.json()["include_pedestrians"])
            response = await client.post("/parameters", json={"area_mode": "coordinate_radius"})
            self.assertEqual(200, response.status_code)
            self.assertIsNone(response.json()["radius_km"])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.runtime = SkillRuntime(BACKEND / "sumo_skills")
        self.request = AsyncMock(return_value=FIXTURE.read_bytes())
        self.patch_request = patch.object(rn, "_request", self.request)
        self.patch_request.start()
        self.addCleanup(self.patch_request.stop)
        self.net_content = VALID_NET
        self.commands = []

    async def fake_process(self, command, log_file=None):
        self.commands.append(command)
        if "--version" in command:
            return "SUMO netconvert offline-test\n"
        output = Path(command[command.index("--output-file") + 1])
        if self.net_content is not None:
            output.write_text(self.net_content, encoding="utf-8")
        if log_file is not None:
            with log_file.open("x", encoding="utf-8") as stream:
                stream.write("offline netconvert log\n")
        return ""

    async def invoke(self, parameters=None, directory=None, **kwargs):
        with patch.object(rn, "find_netconvert", return_value=Path(sys.executable)), \
                patch.object(rn, "run_process", self.fake_process):
            return await self.runtime.invoke(SKILL, PARAMETERS if parameters is None else parameters,
                                             directory or self.root / "output", **kwargs)

    async def test_success_persists_validated_metadata_and_artifacts(self):
        progress = AsyncMock()
        result = await self.invoke(progress=progress)
        self.assertIs(True, result.metadata["validated"])
        self.assertEqual({"osm", "network", "poly", "metadata", "log"}, set(result.artifacts))
        self.assertEqual(result.metadata, json.loads(result.artifacts["metadata"].read_text(encoding="utf-8")))
        self.assertEqual(1, result.metadata["edges"])
        self.assertEqual(2, result.metadata["nodes"])
        self.assertIn("OpenStreetMap", result.metadata["osm_attribution"])
        self.assertTrue(all(path.is_file() and path.stat().st_size for path in result.artifacts.values()))
        self.assertGreaterEqual(progress.await_count, 3)
        self.request.assert_awaited_once()  # Full map endpoint covers the scene, including a valid empty scene.
        self.assertEqual('pass',result.metadata['background']['sumo_load'])

    async def test_vehicle_and_pedestrian_flags_are_controlled(self):
        result = await self.invoke({**PARAMETERS, "vehicle_classes": ["passenger", "bus"],
                                    "include_pedestrians": True, "tls_type": "actuated", "network_name": "sample"})
        command = self.commands[-1]
        self.assertIn("--sidewalks.guess", command)
        self.assertEqual("passenger,bus,pedestrian", command[command.index("--keep-edges.by-vclass") + 1])
        self.assertEqual("actuated", command[command.index("--tls.default-type") + 1])
        self.assertRegex(result.artifacts["network"].name, r'^real_network_\d{8}_\d{6}_\d{6}\.net\.xml$')

    async def test_abnormal_networks_never_write_success_metadata(self):
        bad = (None, "", "<net", "<osm/>", "<net/>",
               VALID_NET.replace('speed="10"', 'speed="nan"'),
               VALID_NET.replace('speed="10"', 'speed="0"'),
               VALID_NET.replace('length="20"', 'length="-1"'),
               VALID_NET.replace('<lane ', '<lane allow="bus" '),
               VALID_NET.replace('from="a"', 'from="missing"'),
               VALID_NET.replace('id="road"', 'id=":internal"'))
        for index, content in enumerate(bad):
            self.net_content = content
            directory = self.root / str(index)
            with self.subTest(content=content), self.assertRaises((ValueError, RuntimeError)):
                await self.invoke(directory=directory)
            self.assertFalse((directory / "metadata.json").exists())

    async def test_nonempty_output_directory_is_never_overwritten(self):
        directory = self.root / "output"
        directory.mkdir()
        sentinel = directory / "existing.net.xml"
        sentinel.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "禁止覆盖"):
            await self.invoke(directory=directory)
        self.assertEqual("keep", sentinel.read_text(encoding="utf-8"))
        self.request.assert_not_awaited()
        self.assertEqual([], self.commands)

    async def test_same_successful_directory_cannot_be_reused(self):
        result = await self.invoke()
        before = {path: path.read_bytes() for path in result.artifacts.values()}
        with self.assertRaisesRegex(ValueError, "禁止覆盖"):
            await self.invoke()
        self.assertEqual(before, {path: path.read_bytes() for path in result.artifacts.values()})

    async def test_invalid_and_incomplete_parameters_fail_before_any_execution(self):
        for raw in ({}, {"area_mode": "bbox"}, {**PARAMETERS, "radius_km": True},
                    {**PARAMETERS, "include_pedestrians": "false"}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                await self.invoke(raw)
        self.assertFalse((self.root / "output").exists())
        self.request.assert_not_awaited()
        self.assertEqual([], self.commands)

    async def test_pre_cancelled_job_never_starts(self):
        event = asyncio.Event()
        event.set()
        with self.assertRaises(asyncio.CancelledError):
            await self.invoke(cancel_event=event)
        self.request.assert_not_awaited()
        self.assertFalse((self.root / "output").exists())

    async def assert_runtime_stops_operation(self, cancel):
        started, stopped, event = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def operation(*args,**kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        self.runtime.timeout_seconds = 5 if cancel else 0.02
        self.runtime.real_network_timeout_seconds = 5 if cancel else 0.02
        with patch.object(rn, "generate_real_network", operation):
            task = asyncio.create_task(self.runtime.invoke(SKILL, PARAMETERS, self.root / "output", cancel_event=event))
            await asyncio.wait_for(started.wait(), 1)
            if cancel:
                event.set()
            with self.assertRaises(asyncio.CancelledError if cancel else RuntimeError) as caught:
                await asyncio.wait_for(task, 2)
            if not cancel:
                self.assertIn("总时限", str(caught.exception))
        self.assertTrue(stopped.is_set())
        self.assertFalse((self.root / "output" / "metadata.json").exists())

    async def test_cancel_waits_for_operation_cleanup(self):
        await self.assert_runtime_stops_operation(True)

    async def test_total_timeout_waits_for_operation_cleanup(self):
        await self.assert_runtime_stops_operation(False)

    async def test_cli_json_parameters_reuse_runtime_validation(self):
        spec = importlib.util.spec_from_file_location("skill_cli_test", BACKEND / "sumo_skills" / SKILL / "scripts" / "generate.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        for index, raw in enumerate(({**PARAMETERS, "radius_km": True},
                                     {**PARAMETERS, "include_pedestrians": "false"}, {})):
            path = self.root / f"parameters-{index}.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.subTest(raw=raw), patch.object(cli, "SkillRuntime", return_value=self.runtime), \
                    self.assertRaises(ValueError):
                await cli._main(SimpleNamespace(parameters=path, output_dir=self.root / "output"))
        self.request.assert_not_awaited()

    async def test_real_netconvert_offline_fixture_produces_valid_road(self):
        try:
            binary = find_netconvert()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        self.runtime.netconvert_binary = str(binary)
        result = await self.runtime.invoke(SKILL, PARAMETERS, self.root / "real")
        self.assertIs(True, result.metadata["validated"])
        self.assertGreater(result.metadata["edges"], 0)
        self.assertGreater(result.metadata["nodes"], 1)
        self.assertEqual(result.metadata["edges"], inspect_network(result.artifacts["network"], ["passenger"])[0]["edges"])
        self.assertEqual(FIXTURE.read_bytes(), result.artifacts["osm"].read_bytes())
        self.assertEqual(result.metadata, json.loads(result.artifacts["metadata"].read_text(encoding="utf-8")))
        self.assertTrue(result.artifacts["log"].is_file())
        net_text = result.artifacts['network'].read_text(encoding='utf-8')
        self.assertNotIn(str(self.root), net_text)
        self.assertNotIn(self.root.as_posix(), net_text)
        self.request.assert_awaited_once()
        self.assertEqual('pass',result.metadata['background']['sumo_load'])


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_nonzero_exit_propagates_and_log_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / "netconvert.log"
            with self.assertRaisesRegex(RuntimeError, "退出码 7"):
                await run_process([sys.executable, "-c", "raise SystemExit(7)"], log)
            before = log.read_bytes()
            with self.assertRaises(FileExistsError):
                await run_process([sys.executable, "-c", "print('bad')"], log)
            self.assertEqual(before, log.read_bytes())

    async def assert_child_reaped(self, cancel):
        created = asyncio.Event()
        processes = []
        spawn = asyncio.create_subprocess_exec
        async def capture(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            processes.append(process)
            created.set()
            return process
        with patch("asyncio.create_subprocess_exec", capture):
            task = asyncio.create_task(run_process([sys.executable, "-c", "import time; time.sleep(60)"]))
            try:
                await asyncio.wait_for(created.wait(), 5)
                if cancel:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    with self.assertRaises(TimeoutError):
                        await asyncio.wait_for(task, 0.02)
                self.assertIsNotNone(processes[0].returncode)
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

    async def test_cancellation_reaps_real_subprocess(self):
        await self.assert_child_reaped(True)

    async def test_timeout_reaps_real_subprocess(self):
        await self.assert_child_reaped(False)


from helpers import JobCase


class RealSkillJobTests(JobCase):
    async def test_worker_accepts_actual_skill_validated_metadata(self):
        try:
            binary = find_netconvert()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        await self.manager.close()
        self.runtime = SkillRuntime(BACKEND / "sumo_skills", netconvert_binary=str(binary))
        self.manager = type(self.manager)(self.sessions, self.root / "real-workspace", self.runtime)
        self.addAsyncCleanup(self.manager.close)
        await self.manager.start()
        with patch.object(rn, "_request", AsyncMock(return_value=FIXTURE.read_bytes())):
            finished = await self.wait(await self.submit(parameters=PARAMETERS, session_id='session-a'))
        self.assertEqual("SUCCESS", finished["status"], finished.get("error"))
        networks = await self.manager.list_networks("alice")
        self.assertEqual(1, len(networks))
        self.assertIs(True, networks[0]["metadata"]["validated"])
        self.assertGreater(networks[0]["metadata"]["edges"], 0)


if __name__ == "__main__":
    unittest.main()
