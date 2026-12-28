"""Manual height comparisons use existing records only. No DEM or point database required."""
import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from planetary_workbench.production_grid import polar_projection
from planetary_workbench.result_view import ResultView


def inspection(size=5, *, shift=0, pole="south", kind="height_check", role="product"):
    _, proj, wkt = polar_projection(pole)[:3]
    grid = dict(proj=proj, wkt=wkt, radius_m=1737400, width=40 // size, height=40 // size,
                extent=[shift, 0, 40 + shift, 40], mask={}, resolution_m=size)
    layer = dict(type="residual" if kind == "height_check" else "elevation",
                 kind=kind, role=role, step="residuals", unit="m")
    laser = dict(kind="csv", purpose="tune", comparison_only=True, n=3, orbits=1,
                 collection="set", reviewed="frozen", source="csv", sha256="s",
                 orbit_version="v1", frame="MOON_ME")
    snap = dict(laser=laser, options=dict(diameter_m=0, purpose="tune"),
                algorithm={"height_residuals.py": "v1"})
    step = dict(result=dict(validation=dict(purpose="tune", status="tuning", diameter_m=0, quadrature=1)))
    return SimpleNamespace(snap=snap, steps={"residuals": step}, file=Mock(), verify=Mock(),
                           entry=Mock(return_value=dict(layer=layer, grid=grid)), spot_table=Mock(return_value={}))


def compare(a, b):
    service = ResultView.__new__(ResultView)
    service.books = SimpleNamespace(get=lambda task, rid, version: {"a": a, "b": b}[rid])
    service.prefix = lambda: "unused"
    # Capture the exact request that would be sent to the raster worker.
    service.analysis = SimpleNamespace(run=lambda prefix, req, seconds: req)
    spec = dict(version="v1", layer="residuals/product")
    return service.request("task", "a", "compare", dict(spec, peer=dict(spec, run="b")))


class ManualHeightComparison(unittest.TestCase):
    def test_unaligned_checks_keep_coverage_and_explain_missing_pairs(self):
        for different in (dict(size=8), dict(shift=5), dict(pole="north")):
            with self.subTest(different=different):
                a, b = inspection(), inspection(**different)
                for req in (compare(a, b), compare(b, a)):
                    self.assertFalse(req["numeric"])
                    self.assertEqual(req["alignment"], "projected_nearest" if "pole" in different else "nearest")
                    self.assertNotIn("spots", req)
                    self.assertRegex(req["spot_warning"], "网格不同.*范围.*未做同点对照.*同一网格")
                a.spot_table.assert_not_called()
                b.spot_table.assert_not_called()

    def test_same_grid_still_needs_the_same_frozen_evidence(self):
        a, b = inspection(), inspection()
        normal = compare(a, b)
        self.assertTrue(normal["numeric"])
        self.assertEqual(normal["spots"]["orbits"], 1)
        self.assertTrue(normal["spots"]["comparison_only"])
        self.assertNotIn("spot_warning", normal)
        b.snap["options"]["diameter_m"] = 5
        conflict = compare(a, b)
        self.assertNotIn("spots", conflict)
        self.assertFalse(conflict["numeric"])
        self.assertIn("直径", conflict["spot_warning"])
        b.spot_table.assert_called_once()

    def test_no_spot_warning_on_other_layers_or_elevation_resampling(self):
        elevation = compare(inspection(kind="dem"), inspection(8, kind="dem"))
        for req in (compare(inspection(role="absolute"), inspection(8, role="absolute")),
                    compare(inspection(), inspection(8, kind="dem")), elevation):
            self.assertNotIn("spot_warning", req)
            self.assertNotIn("spots", req)
        self.assertTrue(elevation["numeric"])
        self.assertEqual(elevation["alignment"], "bilinear")

    @unittest.skipUnless(shutil.which("node"), "需要 Node 检查手动同点对照菜单")
    def test_manual_selector(self):
        subprocess.run(["node", str(Path(__file__).with_name("height_manual_compare.cjs"))],
                       check=True, timeout=10)
