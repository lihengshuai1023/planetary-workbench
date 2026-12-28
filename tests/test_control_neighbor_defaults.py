"""Offline checks at the preview, confirmed-plan and matching request boundaries."""
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import control_edges as edges, control_ground as ground
from planetary_workbench import control_network as network, control_worker as worker
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError


class StopAtRequest(Exception):
    """Do not write a job or invoke a matcher."""


class NeighborDefaults(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "bin").mkdir()
        (self.root / "bin/python").touch()
        store = SimpleNamespace(data_dir=self.root, get_task=lambda key: dict(id=key, revision=1))
        catalog = SimpleNamespace(detail=lambda task, key: dict(
            id=key, path=f"{key}.cub", metadata={}, selected=True, size=1, mtime_ns=1,
            metadata_signature="stub"))
        self.control = network.ControlNetworks(SimpleNamespace(
            store=store, catalog=catalog, environment=lambda: {"selected_prefix": str(self.root)}))
        self.launch = self.enterContext(patch.object(self.control, "_launch", side_effect=lambda task, plan: plan))
        self.enterContext(patch.object(worker.subprocess, "Popen", side_effect=AssertionError("offline only")))
        self.enterContext(patch.object(network, "reference", lambda ref: dict(
            id=ref["id"], path=ref["path"], size=1, sha256="d", attrs=[0, ref["id"]])))
        # All footprints coincide unless a test supplies different spatial evidence.
        self.enterContext(patch.object(edges, "evidence", lambda service, task, refs, prefix:
                                       (dict.fromkeys(range(len(refs))), {}, {})))
        self.enterContext(patch.object(edges, "_project", lambda shapes:
                                       (shapes, dict.fromkeys(combinations(shapes, 2), 1.0))))
        self.enterContext(patch.object(ground.native, "describe_runtime", return_value={}))
        self.enterContext(patch.object(ground.native, "Runtime"))
        self.enterContext(patch.object(ground, "signature", return_value="stub"))
        self.enterContext(patch.object(ground, "_source", self.source))
        self.enterContext(patch.object(ground, "_optics", self.support))
        self.overrides = {}

    @staticmethod
    def source(service, task, run, images):
        grid = dict(width=1024, height=1024, extent=[0, 0, 1024, 1024], resolution_m=1)
        return dict(run=run, grid=grid, camera=images, previous=None, terrain={"sha256": "d"},
                    sensors=["nac"] * len(images), region_sha256=fingerprint(task.get("region")),
                    ortho=[dict(path=f"{i}.tif", sha256="d") for i in range(len(images))])

    def support(self, runtime, request, tag):
        self.assertEqual(tag, "support")
        n = len(request["ortho"])
        pairs = []
        for a, b in combinations(range(n), 2):
            counts = self.overrides.get((a, b), dict(samples=4, interior=3, texture=1, nearby=1))
            pairs.append(dict(left=a, right=b, **counts))
        return dict(frames=[{} for _ in range(n)], pairs=pairs)

    @staticmethod
    def body(mode, guided, n=12, hints="", **options):
        body = dict(ids=list(map(str, range(n))), connections=dict(mode=mode, **options))
        if guided:
            body["guided"] = dict(run="synthetic", hints=hints)
        return body

    def preview(self, *args, **kwargs):
        return self.control.preview("task", self.body(*args, **kwargs))["schedule"]

    def test_omitted_quota_direct_vs_guided(self):
        all_pairs = [list(p) for p in combinations(range(12), 2)]
        for mode in ("auto", "overlap", "bypass"):
            with self.subTest(mode=mode):
                self.assertEqual(edges.planned(self.preview(mode, False)), all_pairs)
                self.assertLess(self.preview(mode, False, neighbors=6)["count"], len(all_pairs))
                blank = self.preview(mode, True)
                if mode == "overlap":
                    self.assertEqual(edges.planned(blank), all_pairs)
                    self.assertEqual(edges.planned(self.preview(mode, True, neighbors=1)), all_pairs)
                else:
                    self.assertEqual(edges.planned(blank), edges.planned(self.preview(mode, True, neighbors=6)))
                    self.assertLess(blank["count"], len(all_pairs))
                    self.assertEqual(edges.planned(self.preview(mode, True, neighbors=12)), all_pairs)

    def test_direct_overlap_unknown_and_disjoint_need_support_or_explicit_request(self):
        # 0 and 1 intersect, 2 is disjoint, 3 has no footprint but shares texture with 1.
        with patch.object(edges, "_project", return_value=({0, 1, 2}, {(0, 1): .5})), \
                patch.object(edges, "evidence", return_value=(dict.fromkeys(range(3)), {}, {1: 1, 3: 1})):
            self.assertEqual(edges.planned(self.preview("overlap", False, 4)), [[0, 1], [1, 3]])
            manual = self.preview("overlap", False, 4, links=[[2, 0], [0, 2], [3, 2]])
            self.assertEqual(edges.planned(manual), [[0, 1], [0, 2], [1, 3], [2, 3]])
        with patch.object(edges, "evidence", return_value=({}, {}, {})):
            self.assertEqual(self.preview("overlap", False, 3)["count"], 0)
            self.assertEqual(self.preview("auto", False, 3)["count"], 3)

    def test_omission_does_not_accept_a_blank_value_in_the_request(self):
        for guided in (False, True):
            for value in (None, "", 0, 33):
                with self.subTest(guided=guided, value=value), self.assertRaisesRegex(ValidationError, "邻景"):
                    self.preview("auto", guided, 3, neighbors=value)

    def test_explicit_quota_only_thins_applicable_modes(self):
        for guided in (False, True):
            with self.subTest(guided=guided):
                self.assertEqual(self.preview("auto", guided, 3, neighbors=1)["count"], 2)
                self.assertEqual(self.preview("bypass", guided, 3, neighbors=1)["count"], 3)
                self.assertEqual(self.preview("overlap", guided, 3, neighbors=1)["count"], 3 if guided else 2)
                self.assertEqual(self.preview("all", guided, 3, neighbors=1)["count"], 3)
                manual = self.preview("manual", guided, 3, neighbors=1, links=[[0, 1], [2, 0]])
                self.assertEqual(edges.planned(manual), [[0, 1], [0, 2]])

    def test_guided_overlap_uses_samples_even_without_texture(self):
        self.overrides = {
            (0, 1): dict(samples=1, interior=0, texture=0, nearby=0),
            (0, 2): dict(samples=0, interior=0, texture=0, nearby=1),
            (1, 2): dict(samples=0, interior=0, texture=0, nearby=0),
        }
        self.assertEqual(edges.planned(self.preview("overlap", True, 3)), [[0, 1]])
        both = self.preview("overlap", True, 3, neighbors=1, links=[[2, 1], [1, 2]])
        self.assertEqual(edges.planned(both), [[0, 1], [1, 2]])
        self.overrides[0, 1]["samples"] = 0
        with self.assertRaisesRegex(ValidationError, "未采到共同"):
            self.preview("overlap", True, 3)
        self.assertEqual(edges.planned(self.preview("overlap", True, 3, links=[[2, 1]])), [[1, 2]])

    def test_manual_and_matchcrater_nominations_are_unioned_once(self):
        hints = ("left,right,id_diameter_bin_px,x1_px,y1_px,x2_px,y2_px,map_x1,map_y1,map_x2,map_y2\n"
                 "2.tif,1.tif,10,2,3,4,5,2,1021,4,1019\n"
                 "1.tif,0.tif,10,2,3,4,5,2,1021,4,1019\n")
        with self.assertRaisesRegex(ValidationError, "手动模式"):
            self.preview("manual", True, 3, hints=hints)
        self.overrides[1, 2] = dict(samples=0, interior=0, texture=0, nearby=0)
        for mode in ("manual", "overlap"):
            with self.subTest(mode=mode):
                s = self.preview(mode, True, 3, hints=hints, links=[[0, 1], [1, 0]])
                self.assertEqual(s["statistics"]["manual"], 2)
                self.assertEqual(edges.planned(s), [[0, 1], [1, 2]] if mode == "manual"
                                 else [[0, 1], [0, 2], [1, 2]])

    def test_preference_is_not_a_degree_cap(self):
        for guided in (False, True):
            with self.subTest(guided=guided):
                baseline = edges.planned(self.preview("auto", guided, 6, neighbors=1))
                self.assertGreaterEqual(len(baseline), 5)
                self.assertTrue(any(sum(i in edge for edge in baseline) > 1 for i in range(6)))
                forced = next(list(p) for p in combinations(range(6), 2) if list(p) not in baseline)
                plan = self.preview("auto", guided, 6, neighbors=1, links=[forced, forced[::-1]])
                self.assertEqual(edges.planned(plan).count(forced), 1)

    def test_changed_review_is_rejected_before_dispatch(self):
        body = self.body("auto", True)
        body["reviewed"] = self.control.preview("task", body)["reviewed"]
        body["connections"]["neighbors"] = 1
        with self.assertRaisesRegex(ValidationError, "重新预览"):
            self.control.start("task", body)
        self.launch.assert_not_called()

    def dispatched_pairs(self, plan):
        with patch.object(worker, "child_environment", return_value={}), \
                patch.object(worker, "atomic_json", side_effect=StopAtRequest) as write:
            with self.assertRaises(StopAtRequest):
                worker._match(self.root, plan, {}, self.root)
        request = write.call_args.args[1]
        if "guided" not in plan:
            return request["edges"]
        self.assertTrue(request["preview_only"])
        self.assertEqual(request["edges"], [])
        raw = dict(images=[{} for _ in plan["images"]])
        with patch.object(ground, "check_source"), patch.object(ground, "digest", return_value="d"), \
                patch.object(ground, "_match_pairs", side_effect=StopAtRequest) as match:
            with self.assertRaises(StopAtRequest):
                ground.solve(self.root, plan, self.root, raw, [], lambda: None, lambda *args: None)
        return [list(pair) for pair in match.call_args.args[5]]

    def test_reviewed_pairs_reach_match_request_in_order(self):
        for guided in (False, True):
            for mode in ("auto", "overlap", "bypass", "manual", "all"):
                with self.subTest(guided=guided, mode=mode):
                    body = self.body(mode, guided, 9, links=[] if mode == "all" else [[0, 4], [4, 0]])
                    preview = self.control.preview("task", body)
                    plan = self.control.start("task", dict(body, reviewed=preview["reviewed"]))
                    self.assertEqual(plan["schedule"], preview["schedule"])
                    expected = edges.planned(preview["schedule"])
                    self.assertEqual(self.dispatched_pairs(plan), expected)
                    if mode == "manual":
                        self.assertEqual(expected, [[0, 4]])
                    elif mode == "all":
                        self.assertEqual(len(expected), 36)
                    else:
                        self.assertEqual(expected.count([0, 4]), 1)
