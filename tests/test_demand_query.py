"""Read-only demand analysis on a native SUMO grid with real turn connections."""
import hashlib
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from helpers import ROOT
from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.traffic_common import load_sumo_lib
from backend.infrastructure.sumo.traffic_query import query_demand
from backend.skill_runtime.runtime import SkillRuntime


def vehicle(identifier, depart, *edges, vclass="passenger", od=None):
    origin, destination = od or (edges[0], edges[-1])
    return SimpleNamespace(id=identifier, depart=depart, edges=edges, vclass=vclass,
                           type_id="custom_" + vclass, origin=origin, destination=destination)


class DemandQueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "grid.net.xml"
            subprocess.run([find_binary("netgenerate"), "--grid", "--grid.number", "3", "-o", path],
                           check=True, capture_output=True)
            tree = ET.parse(path)
            for eid in ("B2B1", "B1B0"):
                tree.find(f"edge[@id='{eid}']").set("name", "中山路")
            tree.write(path, encoding="utf-8")
            cls.net = load_sumo_lib(SimpleNamespace(sumo_home="")).net.readNet(str(path))

    def setUp(self):
        self.catalog = SimpleNamespace(net=self.net, vehicles=[
            vehicle("001", 0, "B2B1", "B1B0"),
            vehicle("002", 899.999, "B2B1", "B1C1"),
            vehicle("003", 900, "B2B1", "B1C1", vclass="bus"),
            vehicle("004", 2700, "A1B1", "B1B0"),
            vehicle("005", None, od=("B2B1", "B1C1")),
        ])

    def query(self, operation, **options):
        result = query_demand(self.catalog, {"operation": operation, **options})
        json.dumps(result, allow_nan=False)
        self.assertIn("计划", result["text"] + (result["chart"] or {}).get("title", ""))
        return result["text"], result["chart"]

    def test_vehicle_total_separates_planned_routes_and_trips(self):
        text, chart = self.query("vehicle_total")
        for value in ("车辆总数：5 辆", "2700", "1 辆发车时间未定", "未计入道路"):
            self.assertIn(value, text)
        self.assertEqual("heatmap", chart["kind"])
        self.assertEqual(3, next(i["count"] for i in chart["items"] if i["label"] == "B2B1"))

    def test_vehicle_total_format_and_repeated_edge(self):
        self.catalog.vehicles = [vehicle("001", 0, "B2B1", "B1B0", "B2B1"),
                                 vehicle("002", 3570, "B2B1", "B1B0")]
        text, chart = self.query("vehicle_total")
        self.assertEqual(text, """车辆总数

1. 车辆概况
- 车辆总数：2 辆

2. 发车时间
- 最早发车时间：0 秒
- 最晚发车时间：3570 秒

3. 道路车流
- 途经车辆最多的路段：B2B1
- 途经车辆数量：2 辆""")
        self.assertEqual(2, chart["items"][0]["count"])

    def test_vehicle_types_group_by_class_retain_type_ids(self):
        text, chart = self.query("vehicle_types")
        for part in ("车辆类别数量：2 种", "车型编号数量：2 种", "乘用车（passenger）4 辆", "公交车（bus）1 辆", "80%", "20%", "custom_bus"):
            self.assertIn(part, text)
        self.assertEqual("donut", chart["kind"])
        self.assertEqual({"passenger": 4, "bus": 1}, {i["label"]: i["count"] for i in chart["items"]})

    def test_counts_before_display_limit_and_no_implicit_operation(self):
        for options in ({}, {"operation": "summary"}):
            with self.assertRaises(ValueError):
                query_demand(self.catalog, options)
        self.catalog.vehicles = []
        for i, edge in enumerate(self.net.getEdges()[:13]):
            entry = vehicle(str(i), i, edge.getID(), "B1C1")
            entry.type_id = f"car_{i}"
            self.catalog.vehicles.append(entry)
        text, _ = self.query("vehicle_types")
        self.assertIn("车辆类别数量：1 种", text)
        self.assertIn("车型编号数量：13 种", text)
        text, chart = self.query("od_distribution")
        for part in ("起点数量：13 个", "终点数量：1 个", "起终点组合（OD）：13 组"):
            self.assertIn(part, text)
        self.assertEqual(len(chart["items"]), 10)

    def test_departures_use_half_open_bins_show_gaps_and_exclude_unknowns(self):
        text, chart = self.query("time_distribution")
        self.assertIn("1 辆", text)
        self.assertIn("1800–2700 秒 0 辆", text)
        self.assertEqual("bars", chart["kind"])
        self.assertEqual([2, 1, 0, 1], [i["count"] for i in chart["items"]])
        _, chart = self.query("time_distribution", interval=1800)
        self.assertEqual([3, 1], [i["count"] for i in chart["items"]])
        for invalid in (0, -1, True, float("nan")):
            with self.assertRaises(ValueError):
                self.query("time_distribution", interval=invalid)

    def test_fractional_bins_do_not_shift_boundary_or_round_away_seconds(self):
        self.catalog.vehicles = [vehicle("a", 0.2, "B2B1"), vehicle("b", 0.3, "B2B1")]
        _, chart = self.query("time_distribution", interval=0.1)
        self.assertEqual([1, 1], [i["count"] for i in chart["items"]])
        self.assertEqual("0.3–0.4", chart["items"][1]["label"])
        self.catalog.vehicles = [vehicle("c", 123456.789, "B2B1")]
        self.assertIn("123456.789", self.query("vehicle_route", vehicle_id="c")[0])

    def test_chart_size_bounded_even_for_sparse_departures(self):
        self.catalog.vehicles[-1].depart = 1_000_000_000
        text, chart = self.query("time_distribution", interval=1)
        self.assertLessEqual(len(chart["items"]), 100)
        self.assertEqual(5, sum(i["count"] for i in chart["items"]))
        self.assertIn("合并", text)

    def test_od_includes_trips_and_maps_directed_pairs(self):
        text, chart = self.query("od_distribution")
        for part in ("起点数量：2 个", "终点数量：2 个", "起终点组合（OD）：3 组", "B2B1 → B1C1"):
            self.assertIn(part, text)
        self.assertEqual("od", chart["kind"])
        self.assertEqual(3, chart["items"][0]["count"])
        self.assertEqual(2, len(chart["items"][0]["points"]))

    def test_road_name_counts_each_vehicle_once_across_segments_and_loops(self):
        self.catalog.vehicles.append(vehicle("006", 0, "B2B1", "B1B2", "B2B1"))
        text, chart = self.query("edge_usage", road="中山路")
        self.assertIn("5 辆", text)
        self.assertEqual({"B1B0", "B2B1"}, {i["label"] for i in chart["items"]})
        self.assertIn("4 辆", self.query("edge_usage", road="B2B1")[0])
        with self.assertRaises(ValueError):
            self.query("edge_usage", road="不存在的路")

    def test_exact_vehicle_route_and_no_invented_path_for_trip(self):
        text, chart = self.query("vehicle_route", vehicle_id="001")
        self.assertIn("B2B1 → B1B0", text)
        self.assertEqual("route", chart["kind"])
        self.assertEqual(["B2B1", "B1B0"], [i["label"] for i in chart["items"]])
        self.assertTrue(chart["context"])
        with self.assertRaises(ValueError):
            self.query("vehicle_route", vehicle_id="1")
        text, chart = self.query("vehicle_route", vehicle_id="005")
        self.assertIn("未", text)
        self.assertEqual("od", chart["kind"])

    def test_turns_follow_sumo_connections_and_incoming_approach(self):
        text, chart = self.query("turn_ratio", junction_id="B1", approach="北进口")
        self.assertIn("66.7%", text)
        self.assertEqual("turns", chart["kind"])
        self.assertEqual({"左转": 2, "直行": 1},
                         {i["label"]: i["count"] for i in chart["items"] if i["count"]})
        self.assertEqual(chart["items"], self.query("turn_ratio", junction_id="B1", approach="B2B1")[1]["items"])
        self.assertIn("右转", self.query("turn_ratio", junction_id="B1")[0])
        with self.assertRaises(ValueError):
            self.query("turn_ratio", junction_id="B1", approach="B1B2")

    def test_empty_demand_and_missing_paths_never_fabricate_observations(self):
        self.catalog.vehicles.clear()
        for op in ("vehicle_total", "vehicle_types", "time_distribution", "od_distribution", "turn_ratio"):
            text, chart = self.query(op, junction_id="B1")
            self.assertIn("0", text)
            self.assertFalse(chart and chart["items"])
        with self.assertRaises(ValueError):
            self.query("other")


class DemandQuerySkillTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_pair_all_seven_queries_are_read_only_and_replayable(self):
        from backend.domain.messages import BotMessage
        from backend.prompts.history_builder import HistoryBuilder

        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            runtime = SkillRuntime(ROOT / "backend/sumo_skills")
            net, flow = directory / "grid.net.xml", directory / "sample.rou.xml"
            subprocess.run([find_binary("netgenerate"), "--grid", "--grid.number", "3", "-o", net],
                           check=True, capture_output=True)
            flow.write_text('<routes><route id="route" edges="B2B1 B1C1"/>'
                            '<vehicle id="0001" depart="0" route="route"/>'
                            '<vehicle id="0002" depart="900"><route edges="B2B1 B1B0"/></vehicle>'
                            '<trip id="trip" depart="901" from="B2B1" to="B1C1"/></routes>', encoding="utf8")
            originals = {f: f.read_bytes() for f in directory.iterdir()}
            inputs = dict(network_id="network", demand_id="demand", source_file=str(net), demand_file=str(flow),
                          source_sha256=hashlib.sha256(originals[net]).hexdigest(),
                          demand_sha256=hashlib.sha256(originals[flow]).hexdigest())
            from backend.skill_runtime.demand_models import DemandSources, DemandQuery
            from backend.infrastructure.sumo.demand_skills import checked_catalog
            catalog = await checked_catalog(DemandSources(**inputs), runtime)
            self.assertEqual(len(catalog.vehicles), 3)
            for invalid in ({}, {"operation": "summary"}):
                with self.assertRaises(ValueError):
                    DemandQuery(**inputs, **invalid)
            for operation, options, expected in [
                    ("vehicle_total", {}, "3 辆"), ("time_distribution", {}, "2 辆"),
                    ("vehicle_types", {}, "100%"), ("od_distribution", {}, "2 组"),
                    ("edge_usage", {"road": "B2B1"}, "2 辆"),
                    ("vehicle_route", {"vehicle_id": "0001"}, "B2B1 → B1C1"),
                    ("turn_ratio", {"junction_id": "B1", "approach": "北进口"}, "50.0%")]:
                with self.subTest(operation=operation):
                    params = dict(inputs, operation=operation, **options)
                    result = await runtime.invoke("traffic-query-skill", params)
                    self.assertFalse(result.artifacts)
                    self.assertIn(expected, result.metadata["text"])
                    from backend.domain.interaction import ActionResult
                    evidence = ActionResult(**result.metadata)
                    self.assertEqual(evidence.totals['vehicle_count'], 3)
                    if operation == 'edge_usage':
                        self.assertEqual(evidence.totals['matching_vehicles'], 2)
                    message = BotMessage.from_dict(BotMessage(text=evidence.text, chart=evidence.chart).to_dict())
                    history = HistoryBuilder.render_chat_history_bot_message(message, SimpleNamespace(session_id="a"))
                    self.assertEqual(result.metadata["chart"], history.chart)
                    self.assertTrue(history.chart["items"])
                    self.assertNotIn("context", history.text)
            self.assertEqual(originals, {f: f.read_bytes() for f in directory.iterdir()})
