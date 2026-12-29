"""Three tiny local cubes with two disjoint pair overlaps. No production or network."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.domain import MOON_CRS, ValidationError
from planetary_workbench.production_inputs import describe_camera
from planetary_workbench.production_plan import make_plan
from planetary_workbench.service import WorkbenchService
from test_processed_pairs import cube
from test_shapefiles import AVAILABLE


@unittest.skipUnless(AVAILABLE, "需要投影和几何依赖")
class LocalPairScope(unittest.TestCase):
    def setUp(self):
        from shapely.geometry import box, mapping
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = service = WorkbenchService(root / "data")
        self.addCleanup(service.downloads.close)
        self.enterContext(patch("planetary_workbench.online_search.metadata_request", side_effect=AssertionError))
        self.enterContext(patch.object(service.production, "_launch", side_effect=AssertionError))
        self.tid = service.store.create_task(dict(name="三景两对"))["id"]
        for i, x in enumerate((-.03, -.01, .01)):
            path = cube(root / f"M01314280{i+1}SE.cub", i, "camera")
            label = describe_camera(path, declared=True)
            meta = dict(product_id=label["product_id"], observed_at=label["start"], resolution_m=1.4,
                        sub_spacecraft_latitude=0, sub_spacecraft_longitude=i-1, spacecraft_altitude_m=100000,
                        footprint=mapping(box(x, -.02, x+.03, .02)), coordinate_system=MOON_CRS)
            Path(str(path)+".meta.json").write_text(json.dumps(meta))
            service.catalog.import_path(self.tid, str(path))

    def review(self, **opts):
        return self.service.pairs.run(self.tid, dict(source="local", **opts))

    def test_legacy_request_without_aoi_can_recommend_and_pass_both_pairs(self):
        data = self.review(filters=dict(min_overlap=5))
        self.assertEqual(data["output_scope"], "images")
        self.assertEqual(data["matched"], 2)
        body = dict(token=data["selection_token"], indices=[0, 1], mask="texture")
        selected = self.service.pairs.coverage(self.tid, dict(body, recommend=True))
        self.assertCountEqual(selected["indices"], [0, 1])
        preview = self.service.pairs.coverage(self.tid, body)
        self.assertEqual(preview["areas"]["dem"], 0)
        self.assertGreater(preview["areas"]["unknown"], 0)
        pairs = [{k:data["items"][i][k]["id"] for k in ("left","right")} for i in selected["indices"]]
        ids = list(dict.fromkeys(v for pair in pairs for v in pair.values()))
        self.assertEqual(len(ids), 3)
        with patch("planetary_workbench.production_footprints.sample_missing", side_effect=AssertionError):
            snap = make_plan(self.service.catalog, dict(selected_prefix=str(self.root/"none"), auxiliary=[]),
                             self.tid, dict(mode="dem", resolution_m=5, pair_mode="local", image_ids=ids,
                                            pairs=pairs, output_scope="images", confirm_calibrated=True))["snapshot"]
        self.assertEqual(snap["options"]["pairs"], pairs)
        self.assertEqual(snap["extent_evidence"]["pair_count"], 2)
        self.assertIsNone(snap["task_region"])
        self.assertFalse(self.service.store.get_task(self.tid).get("region"))

    def test_explicit_area_and_filters_are_not_broadened(self):
        for opts in (dict(output_scope="task"), dict(filters=dict(min_effective=0)),
                     dict(filters=dict(min_coverage=10)), dict(effective_status="known")):
            with self.subTest(opts=opts), self.assertRaises(ValidationError):
                self.review(**opts)
        self.service.store.update_task(self.tid, dict(task=dict(name="只取第一对"), revision=1,
            bounds=dict(west=-.009, east=-.001, south=-.01, north=.01)))
        self.assertEqual(self.review()["matched"], 1)
        self.assertEqual(self.review(output_scope="task",filters=dict(min_coverage=50))["matched"], 1)
        self.assertEqual(self.review(output_scope="images")["matched"], 2)
