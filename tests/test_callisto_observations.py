"""校验扩展目录、清单冻结、足迹拓扑和配对结果，不联网。"""
import importlib.util
import io
import unittest
from collections import Counter

from planetary_workbench import callisto_catalog as source, callisto_observations as obs
from planetary_workbench.domain import ValidationError


class CallistoObservations(unittest.TestCase):
    def test_sources_and_files(self):
        records = obs.catalog()["images"]
        self.assertEqual(Counter(r["src"] for r in records),
                         dict(VG1=488, VG2=343, CO=38, LORRI=9, MVIC=4, NIMS=174, JUNO=2))
        files = source.files_for([r["id"] for r in records])
        self.assertEqual(len(files), 1942)
        self.assertEqual(len({f["relative_path"] for f in files}), len(files))
        for f in files:
            self.assertNotIn("..", f["relative_path"])
            self.assertTrue(f["url"].startswith((obs.IMG, obs.RMS)))
            if f["instrument"] == "NIMS":
                self.assertGreater(f["bytes"], 512)
            else:
                self.assertRegex(f["archive_md5"], "^[0-9a-f]{32}$")
        self.assertEqual(len(source.files_for(["30C0014", "vg-iss-1-j-c1642211"])), 4)

    def test_refuse_changed_files(self):
        r = source.files_for(["vg-iss-1-j-c1642211"])[0]
        with self.assertRaises(ValidationError):
            source.verify_download(r, io.BytesIO(), 12, "0" * 64, "f" * 32)
        n = source.files_for(["NIMS-G1C001TI"])[0]
        with self.assertRaises(ValidationError):
            source.verify_download(n, io.BytesIO(b"CALLISTO NIMS"), n["bytes"], "0" * 64)
        with self.assertRaises(ValidationError):
            source.files_for(["vg-iss-1-j-c1642211/../invalid.img"])

    def test_stereo_geometry(self):
        geom = obs.catalog()["footprints"]
        self.assertEqual(len(geom), 779)
        self.assertTrue(all(r["src"] in {"VG1","VG2"} for r in obs.images().values() if r["id"] in geom))
        pairs = obs.pairs()
        self.assertEqual(len(pairs), len({tuple(sorted((p["left"], p["right"]))) for p in pairs}))
        for p in pairs:
            self.assertNotEqual(p["left"], p["right"])
            self.assertTrue(geom[p["left"]] and geom[p["right"]] and p["common"])
            self.assertTrue(5 <= p["overlap"] <= 100 and 2 <= p["angle"] <= 75)
            self.assertTrue(p["area"] > 0 and 1 <= p["ratio"] <= 8)

    @unittest.skipUnless(importlib.util.find_spec("shapely"), "需要区域处理组件")
    def test_valid_polygons_and_intersections(self):
        from shapely.geometry import shape
        def polygon(coords):
            g = shape(dict(type="MultiPolygon", coordinates=coords))
            self.assertTrue(g.is_valid and g.area > 0)
            w, s, e, n = g.bounds
            self.assertTrue(-180 <= w < e <= 180 and -90 <= s < n <= 90)
            return g
        footprints = {k: polygon(g) for k, g in obs.catalog()["footprints"].items()}
        for p in obs.pairs():
            common = polygon(p["common"])
            self.assertTrue(common.intersects(footprints[p["left"]]))
            self.assertTrue(common.intersects(footprints[p["right"]]))
