"""Uploads exercise real bytes, projection and owner/task isolation."""
import io
import json
import math
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.uploads import UploadStore


def polygon(west=116.4, south=39.9, size=.01):
    return {"type": "Polygon", "coordinates": [[[west, south], [west + size, south],
            [west + size, south + size], [west, south + size], [west, south]]]}


def encoded(value):
    return json.dumps(value).encode("utf-8")


def zipped(parts):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return result.getvalue()


def shapefile_zip(projected=True, missing=None):
    import shapefile
    from pyproj import CRS, Transformer
    shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    writer = shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POLYGON)
    writer.field("zone_id", "C")
    points = polygon()["coordinates"][0]
    crs = CRS.from_epsg(3857 if projected else 4326)
    if projected:
        transformer = Transformer.from_crs(4326, crs, always_xy=True)
        points = [transformer.transform(*point) for point in points]
    writer.poly([points])
    writer.record("east")
    writer.close()
    parts = {"zones.shp": shp.getvalue(), "zones.shx": shx.getvalue(),
             "zones.dbf": dbf.getvalue(), "zones.prj": crs.to_wkt()}
    if missing:
        parts.pop("zones." + missing)
    return zipped(parts)


class UploadStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = UploadStore(self.root)
        self.addCleanup(self.directory.cleanup)

    def test_only_verified_region_upload_history_can_restore_missing_scope(self):
        from scripts.migrate_region_inputs import migrate_owner
        import hashlib
        data = encoded(polygon())
        item = self.create()
        obj = dict(type='upload', id=item['id'], attributes=dict(file_sha256='wrong'))
        session = dict(session_id='s', turns=[dict(user_message=dict(object=obj))])
        def run(apply=False):
            return migrate_owner(self.store, 'owner', [session], self.root / 'backup', apply=apply)
        self.assertEqual(0, run(True))
        obj['attributes']['file_sha256'] = hashlib.sha256(data).hexdigest()
        self.assertEqual(1, run())
        self.assertFalse(self.store.list_regions('owner', 's'))
        self.assertEqual(1, run(True))
        self.assertEqual(0, run(True))
        self.assertEqual(data,self.store.region_path('owner',item['id'],'s').read_bytes())
        self.assertFalse(self.store.list_regions('owner','other'))
        self.assertEqual(1,len(list((self.root / 'backup').rglob('*.json'))))

    def test_region_input_session_scope_and_integrity(self):
        data = encoded(polygon())
        item = self.store.create('owner', data, 'region.geojson', 'task', session_id='a')
        saved, = self.store.list_regions('owner', 'a')
        self.assertEqual(item['id'], saved['id'])
        self.assertTrue(saved['created_at'].endswith('Z'))
        self.assertFalse(self.store.list_regions('owner','b'))
        self.assertFalse(self.store.list_regions('other','a'))
        with self.assertRaises(ValueError):
            self.store.get('owner',item['id'],session_id='b')
        with self.assertRaises(ValueError):
            self.store.get('owner',item['id'],'other_task')
        path = self.store.region_path('owner',item['id'],'a')
        self.assertEqual(data, path.read_bytes())
        path.write_bytes(b'changed')
        self.assertFalse(self.store.list_regions('owner','a'))

    def create(self, data=None, filename="area.geojson", task="task-1"):
        return self.store.create("owner", encoded(polygon()) if data is None else data, filename, task)

    def test_polygon_safe_descriptor_and_durable_original(self):
        descriptor = self.create(filename="../../area.geojson")
        self.assertEqual("area.geojson", descriptor["name"])
        self.assertEqual("geojson", descriptor["kind"])
        self.assertEqual("EPSG:4326", descriptor["crs"])
        self.assertEqual(["polygon"], descriptor["available_modes"])
        self.assertEqual([116.4, 39.9, 116.41000000000001, 39.91], descriptor["bbox"])
        self.assertEqual(1, descriptor["feature_count"])
        self.assertEqual(descriptor, UploadStore(self.root).get("owner", descriptor["id"], "task-1"))
        self.assertEqual({"id", "name", "kind", "bbox", "available_modes", "zone_ids", "feature_count", "crs"}, set(descriptor))
        self.assertTrue(any(path.read_bytes() == encoded(polygon()) for path in self.root.rglob("*") if path.is_file()))

    def test_zones_can_select_subset_and_never_leak_other_owners_or_tasks(self):
        collection = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"zone_id": "east"}, "geometry": polygon()},
            {"type": "Feature", "id": "west", "properties": {}, "geometry": polygon(116.38)}]}
        descriptor = self.create(encoded(collection))
        self.assertEqual(["east", "west"], descriptor["zone_ids"])
        self.assertIn("taz_extent", descriptor["available_modes"])
        subset = self.store.get("owner", descriptor["id"], "task-1", ["east"])
        self.assertAlmostEqual(116.4, subset["bbox"][0])
        self.assertEqual(["east", "west"], subset["zone_ids"])
        for owner, upload_id, task, zones in [
            ("another", descriptor["id"], "task-1", None),
            ("owner", descriptor["id"], "task-2", None),
            ("owner", "../../metadata", None, None),
            ("owner", descriptor["id"], "task-1", ["absent"]),
            ("owner", descriptor["id"], "task-1", []),
        ]:
            with self.subTest(owner=owner, task=task, zones=zones), self.assertRaises(ValueError):
                self.store.get(owner, upload_id, task, zones)

    def test_csv_bom_case_and_singleton_have_buffered_wgs84_extent(self):
        descriptor = self.create(b"\xef\xbb\xbfo_LON,o_LAT,d_lon,d_lat\n116.4,39.9,116.4,39.9\n", "trips.csv")
        self.assertEqual(["od_extent"], descriptor["available_modes"])
        self.assertEqual("od_csv", descriptor["kind"])
        self.assertEqual(1, descriptor["feature_count"])
        west, south, east, north = descriptor["bbox"]
        self.assertLess(west, 116.4)
        self.assertGreater(east, 116.4)
        self.assertLess(south, 39.9)
        self.assertGreater(north, 39.9)
        self.assertLess(east - west, .01)

    def test_every_csv_row_is_validated(self):
        for row in ["116.4,39.9,NaN,39.9", "116.4,39.9,181,39.9", "116.4,39.9,,39.9", "116.4,39.9,116.4", "116.4,39.9,116.4,39.9,extra"]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.create(("O_lon,O_lat,D_lon,D_lat\n116.4,39.9,116.4,39.9\n" + row).encode(), "trips.csv")
        for data in [b"lon,lat\n1,2\n", b"O_lon,O_lat,D_lon,D_lat\n"]:
            with self.assertRaises(ValueError):
                self.create(data, "trips.csv")

    def test_invalid_geometry_leaves_no_uploads(self):
        bad = [
            {"type": "Point", "coordinates": [116, 40]},
            {"type": "Polygon", "coordinates": [[[116, 40], [116.01, 40], [116, 40.01]]]},
            {"type": "Polygon", "coordinates": [[[116, 40], [116.01, 40.01], [116, 40.01], [116.01, 40], [116, 40]]]},
            {"type": "Polygon", "coordinates": [[[116, 40], [math.inf, 40], [116, 40.01], [116, 40]]]},
            {"type": "FeatureCollection", "features": []},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.create(encoded(data))
        self.assertFalse(any(path.is_file() for path in self.root.rglob("*")))

    def test_large_valid_polygon_and_od_extents_are_accepted(self):
        self.assertEqual(4, len(self.create(encoded(polygon(size=1)))['bbox']))
        self.assertEqual(4, len(self.create(b'O_lon,O_lat,D_lon,D_lat\n0,0,1,1\n', 'trips.csv')['bbox']))

    def test_projected_geojson_and_complete_shapefile_transform_coordinates(self):
        from pyproj import Transformer
        transformer = Transformer.from_crs(4326, 3857, always_xy=True)
        geometry = polygon()
        geometry["coordinates"][0] = [transformer.transform(*point) for point in geometry["coordinates"][0]]
        geometry["crs"] = {"type": "name", "properties": {"name": "EPSG:3857"}}
        for data, name, kind in [(encoded(geometry), "mercator.geojson", "geojson"), (shapefile_zip(), "zones.zip", "shapefile")]:
            with self.subTest(name=name):
                descriptor = self.create(data, name)
                self.assertEqual(kind, descriptor["kind"])
                for expected, actual in zip([116.4, 39.9, 116.41, 39.91], descriptor["bbox"]):
                    self.assertAlmostEqual(expected, actual, places=7)

    def test_zip_rejects_incomplete_ambiguous_traversal_symlink_and_bomb(self):
        bad = [shapefile_zip(missing="prj"), zipped({"../evil.shp": b"bad"}),
               zipped({"C:/evil.shp": b"bad"}), zipped({"many.txt": b"0" * (51 * 1024 * 1024)}),
               zipped({str(i): b"x" for i in range(33)})]
        symlink_buffer = io.BytesIO()
        with zipfile.ZipFile(symlink_buffer, "w") as archive:
            info = zipfile.ZipInfo("link.shp")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "elsewhere")
        bad.append(symlink_buffer.getvalue())
        original = zipfile.ZipFile(io.BytesIO(shapefile_zip()))
        parts = {name: original.read(name) for name in original.namelist()}
        parts.update({"other" + Path(name).suffix: data for name, data in list(parts.items())})
        bad.append(zipped(parts))
        for data in bad:
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                self.create(data, "zones.zip")

    def test_oversized_and_unsupported_uploads_are_rejected(self):
        for data, filename in [(b"x" * (10 * 1024 * 1024 + 1), "big.geojson"), (b"{}", "data.exe"), (b"", "empty.csv")]:
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                self.create(data, filename)

    def test_parallel_creates_are_unique_and_readable(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            descriptors = list(pool.map(lambda _: self.create(), range(12)))
        self.assertEqual(12, len({item["id"] for item in descriptors}))
        for descriptor in descriptors:
            self.assertEqual(descriptor, self.store.get("owner", descriptor["id"], "task-1"))

    def test_feature_multipolygon_holes_and_nonzero_self_intersection(self):
        exterior = polygon()["coordinates"][0]
        hole = polygon(116.402, 39.902, .002)["coordinates"][0]
        feature = {"type": "Feature", "properties": {}, "geometry": {
            "type": "Polygon", "coordinates": [exterior, hole]}}
        self.assertEqual(1, self.create(encoded(feature))["feature_count"])
        multiple = {"type": "MultiPolygon", "coordinates": [polygon()["coordinates"], polygon(116.42)["coordinates"]]}
        self.assertAlmostEqual(116.43, self.create(encoded(multiple))["bbox"][2])
        invalid = [
            {"type": "Polygon", "coordinates": [exterior, polygon(116.42)["coordinates"][0]]},
            {"type": "Polygon", "coordinates": [exterior, hole, hole]},
            {"type": "MultiPolygon", "coordinates": [polygon()["coordinates"], polygon(116.405)["coordinates"]]},
            {"type": "Polygon", "coordinates": [[[116.4, 39.9], [116.42, 39.92], [116.4, 39.92], [116.41, 39.9], [116.4, 39.9]]]},
        ]
        for geometry in invalid:
            with self.subTest(geometry=geometry), self.assertRaises(ValueError):
                self.create(encoded(geometry))

    def test_resource_caps_validate_before_publishing(self):
        geometry = polygon()
        geometry["coordinates"] = [[geometry["coordinates"][0][0]] * 100_001]
        collection = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {}, "geometry": polygon()}] * 10_001}
        for value in [geometry, collection]:
            with self.assertRaises(ValueError):
                self.create(encoded(value))
        data = b"O_lon,O_lat,D_lon,D_lat\n" + b"116.4,39.9,116.4,39.9\n" * 50_001
        with self.assertRaises(ValueError):
            self.create(data, "trips.csv")
        self.assertFalse(any(path.is_file() for path in self.root.rglob("*")))

    def test_original_tampering_is_rejected(self):
        descriptor = self.create()
        original = next(self.root.rglob("original"))
        original.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.store.get("owner", descriptor["id"], "task-1")

    def test_geojson_does_not_trust_an_explicit_null_or_empty_crs(self):
        for declaration in [None, "", {"type": "link", "properties": {"href": "http://untrusted.invalid/crs"}}]:
            geometry = polygon()
            geometry["crs"] = declaration
            with self.subTest(crs=declaration), self.assertRaises(ValueError):
                self.create(encoded(geometry))


if __name__ == "__main__":
    unittest.main()
