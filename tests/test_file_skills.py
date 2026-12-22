import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.domain.state import DialogueState
from backend.domain.task_context import TaskContext
from backend.agent.tools.inspection import available_tools, execute
from backend.service.resource_service import bind
from backend.service.upload_service import register_files
from backend.uploads import UploadStore

OD = '起点经度,起点纬度,终点经度,终点纬度,出行量\n116.1,39.1,116.2,39.2,12\n'.encode()
MATRIX = '起点分区,终点分区,车辆数\n001,002,8\n'.encode()


class FileSkillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = UploadStore(Path(directory.name))
        self.manager = SimpleNamespace(upload_store=self.store)
        self.state = DialogueState("owner")
        self.state.start_session()
        self.sid = self.state.current_session_id
        self.task = TaskContext("traffic_generation", slots={"method": "taz_od"})
        self.state.start_active_task(self.task)

    async def test_mapping_and_raw_download(self):
        record = self.store.create_input("owner", self.sid, "t", "od_matrix", MATRIX, "a.csv")
        args = ("owner", record["id"], self.sid)
        self.assertEqual(self.store.input_path(*args).read_bytes(), MATRIX)
        canonical = self.store.execution_path(*args)
        self.assertEqual(canonical.read_text(encoding="utf-8-sig").splitlines(),
                         ["origin_zone,destination_zone,vehicle_count", "001,002,8"])
        with self.assertRaises(ValueError):
            self.store.execution_path("owner", record["id"], "other")
        canonical.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.store.execution_path(*args)

    async def test_region_and_traffic_use_same_od(self):
        record = self.store.create("owner", OD, "od.csv", "t", session_id=self.sid)
        self.assertEqual(record["available_modes"], ["od_extent"])
        self.assertEqual(self.store.region_path("owner", record["id"], self.sid).read_bytes(), OD)
        control = dict(resource_type="demand_input", roles=["od_data"], role="od_data")
        row, = await register_files(self.manager, self.state, control, [(OD, "od.csv")])
        self.assertIn("vehicle_count", row["columns"])
        self.assertIn("origin_lon", row["columns"])

    async def test_pre_network_inspection_and_revision(self):
        for version in (1, 2):
            row = self.store.create_input("owner", self.sid, "t", "od_matrix",
                                          MATRIX.replace(b",8", f",{version}".encode()), "a.csv")
            bind(self.state, row, "od_matrix", "od_matrix")
            self.assertIn("inspect_files", available_tools(self.state))
            result = await execute(self.manager, self.state, "inspect_files")
            self.assertIn("od_matrix", result.text)
            self.assertNotIn("001,002", result.text)
            self.assertEqual(self.task.file_history["od_matrix"][-1]["version"], version)
            self.assertFalse(self.task.confirmed_fingerprint)
        comparison = await execute(self.manager, self.state, 'compare_file_versions')
        self.assertIn('文件内容已变化', comparison.text)
        self.assertIn('摘要差异项 无', comparison.text)
        restored = TaskContext.from_dict(self.task.to_dict())
        self.assertEqual(restored.file_history, self.task.file_history)

    def test_colliding_headers_fail_closed(self):
        with self.assertRaises(ValueError):
            self.store.create_input("owner", self.sid, "t", "od_matrix",
                                    "起点分区,origin_zone,终点分区,车辆数\n01,01,02,2".encode(), "a.csv")

    async def test_guides_are_readable_but_never_executable(self):
        from backend.agent.skill_discovery import ROOT, SKILLS, skill_files
        from backend.skill_runtime.runtime import SkillRuntime
        runtime = SkillRuntime(ROOT)
        for name in ("file-analysis-skill", "task-orchestration-skill"):
            with self.subTest(skill=name):
                self.assertTrue(skill_files()[f'/skills/{name}/SKILL.md'].strip())
                self.assertNotIn(name, SKILLS)
                with self.assertRaisesRegex(ValueError, "规划器"):
                    await runtime.invoke(name, {})

    async def test_mapping_suggestion_is_scoped_and_visible_at_confirmation(self):
        from backend.domain.messages import UserMessage, MessageType
        from backend.agent.skill_discovery import skill_files
        from backend.agent.tools.column_mapping import Proposal
        raw = b"fromTAZ,toTAZ,nTrips\n001,002,8\n"
        columns = [dict(index=i, field=name) for i, name in enumerate(
            ["origin_zone", "destination_zone", "vehicle_count"])]
        planner = SimpleNamespace(_structured=AsyncMock(return_value=Proposal(columns=columns)))
        control = dict(resource_type="demand_input", roles=["od_matrix"], role="od_matrix")
        parts = [(raw, "data.csv")]
        row, = await register_files(self.manager, self.state, control, parts, planner=planner)
        request = json.loads(planner._structured.await_args.args[0]["user_message"])
        self.assertEqual(request["guide"], skill_files()['/skills/file-analysis-skill/SKILL.md'])
        self.assertNotIn("001,002", str(planner._structured.await_args))
        self.assertEqual(row['mapping']['nTrips'], 'vehicle_count')
        bind(self.state, row, 'od_matrix', 'od_matrix')
        self.state.begin_turn(UserMessage('owner', 't1', MessageType.TEXT, text="列映射"))
        self.task.output_mode = 'default'
        from backend.agent.context_builder import project
        self.assertIn('nTrips',str(project(self.task)['evidence']['files']))
        planner._structured.return_value = Proposal(columns=[dict(index=2,field='lat')])
        with self.assertRaises(ValueError):
            await register_files(self.manager, self.state, control, parts, planner=planner)

    async def test_matrix_check_before_network_and_after_replacement(self):
        async def paths(owner, inputs, sid):
            return {k:self.store.execution_path(owner, v, sid) for k,v in inputs.items()}
        self.manager.traffic_input_files = paths
        matrix = self.store.create_input("owner", self.sid, "t", "od_matrix", MATRIX, "od.csv")
        bind(self.state, matrix, 'od_matrix', 'od_matrix')
        for code, expected in [('003','未找到编号'), ('002','预检通过')]:
            data = f'<additional><taz id="001"/><taz id="{code}"/></additional>'.encode()
            row = self.store.create_input("owner", self.sid, "t", "zones", data, "zones.xml")
            bind(self.state, row, 'zones', 'zones')
            checked = await execute(self.manager, self.state, 'check_file_compatibility')
            self.assertIn(expected, checked.text)
            self.assertEqual(self.task.slots['inputs']['od_matrix'], matrix['id'])
        diff = await execute(self.manager, self.state, 'compare_file_versions')
        self.assertIn("v2",diff.text)

    async def test_changed_paths_fail_before_binding(self):
        from backend.uploads.analysis import intake
        from backend.service.path_inputs import checked_input
        from backend.config.config import settings
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings,'local_input_roots',tmp), intake():
            path = Path(tmp)/'input.csv'
            path.write_bytes(OD)
            self.assertEqual(checked_input(str(path))[1], OD)
            path.write_bytes(MATRIX)
            with self.assertRaisesRegex(ValueError, "变化"):
                checked_input(str(path))
