"""Native-pixel separation across manual, automatic and inherited control versions."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from planetary_workbench import control_ground as ground, control_import, control_measurements as cm
from planetary_workbench import control_inheritance, control_network, joint_model, joint_transfer
from planetary_workbench.domain import ValidationError
from test_control_measurements import draft, network, row
from test_control_inheritance import match, point


class PixelRoles(unittest.TestCase):
    def setUp(self):
        _, _, self.net = network()
        self.i, self.x, self.y = self.net["points"][0]["measures"][0]
        self.manual = draft(cm.record(self.net, None))
        self.manual.update(purpose="check", links=[[0, 1]],
                           measures=[row(0, self.x + .5, self.y), row(1, 74, 33)])

    def test_automatic_fit_and_manual_holdout_use_native_pixel_edges(self):
        self.assertEqual(cm.native_pixel(0, .5, 2.5), (0, 1, 3))
        self.assertNotEqual(cm.native_pixel(0, 4, 5), cm.native_pixel(1, 4, 5))
        allowed = cm.revise(self.net, self.manual)
        code = self.manual["track_id"]
        self.assertEqual(joint_model.tracks(allowed)[code]["sl"][0], (self.x+.5, self.y))
        moved = draft(cm.record(allowed, code))
        moved["measures"][0]["sample"] = self.x + .499
        with self.assertRaisesRegex(ValidationError, "跨用途"):
            cm.revise(allowed, moved)
        moved["purpose"] = "fit"
        fit = cm.revise(allowed, moved)
        self.assertEqual(joint_model.tracks(fit)[code]["sl"][0], (self.x+.499, self.y))

    def test_legacy_cross_use_cannot_be_solved_but_can_be_deactivated(self):
        parent = cm.revise(self.net, self.manual)
        code = self.manual["track_id"]
        for initial in (False, True):
            legacy = deepcopy(parent)
            m = legacy["overrides"][code]["measures"][0]
            if initial:
                m["initial"] = [self.x + .01, self.y + .1]
            else:
                m.update(sample=self.x+.01, line=self.y+.1)
            with self.assertRaisesRegex(ValidationError, "跨用途"):
                joint_model.tracks(legacy)
            with patch.object(control_network, "_run"), patch.object(control_network, "_state"), \
                 patch.object(control_network, "_version", return_value=(legacy, "frozen")):
                with self.assertRaisesRegex(ValidationError, "跨用途"):
                    control_network.frozen_pair(None, "task", dict(run_id="parent", version="v"), ["0","1"])
            fix = draft(cm.record(legacy, code))
            fix["measures"][0]["active"] = False
            self.assertNotIn(code, joint_model.tracks(cm.revise(legacy, fix)))

    def test_import_shared_check_is_valid_but_tune_may_not_reuse_check(self):
        images = [dict(id=i, product=i, name=i, path=i+".img") for i in "ab"]
        csv = ("point_id,image_id,sample_1based,line_1based,purpose\n"
               "p,a,5,8,fit\np,b,6,9,fit\nc,a,9,12,check\nc,b,40,61,check\n"
               "d,a,9,12,check\nd,b,25,72,check\n")
        self.assertEqual(len(control_import.parse(csv, images)[1]), 3)
        bad = csv.replace("d,a,9,12,check", "d,a,9.01,12.1,tune").replace("d,b,25,72,check", "d,b,25,72,tune")
        with self.assertRaisesRegex(ValidationError, "跨用途"):
            control_import.parse(bad, images)

    def test_legacy_conflicts_can_be_deactivated_one_track_at_a_time(self):
        initial = cm.revise(self.net, self.manual)
        second = draft(cm.record(initial, None))
        second.update(purpose="tune", measures=[row(0, 39, 21), row(1, 35, 41)], links=[[0, 1]])
        legacy = cm.revise(initial, second)
        for edit, p in zip((self.manual, second), legacy["points"][:2]):
            _, x, y = p["measures"][0]
            legacy["overrides"][edit["track_id"]]["measures"][0].update(sample=x+.01, line=y+.01)
        def disable(version, edit):
            change = draft(cm.record(version, edit["track_id"]))
            change["measures"][0]["active"] = False
            return cm.revise(version, change)
        first = disable(legacy, self.manual)
        self.assertIn("暂不能平差", "".join(first["summary"]["warnings"]))
        with self.assertRaisesRegex(ValidationError, "跨用途"):
            joint_model.tracks(first)
        corrected = disable(first, second)
        self.assertEqual(len(joint_model.tracks(corrected)), len(self.net["points"]))

    def test_within_one_edge_and_after_an_extension_the_pixel_is_reserved(self):
        opts = ground.options(dict(minimum=3))
        source = dict(options=opts, run_sha256="run", previous=None, terrain=dict(sha256="d"),
                      ortho=[], algorithm="v")
        pairs = [dict(left=a, right=b) for a,b in [(0, 1), (1, 2)]]
        raw = dict(images=self.net["images"], pairs=[], schedule=dict(pairs=pairs, guided={}, supplement={}))
        nearby = [point(1, 2, x, y) for x,y in ((99.1, 99.01), (30, 30), (165, 30), (30, 210))]
        data = {(0, 1):match([point(0, 1, 99, 99, "check"), point(0, 1, 99.2, 99.3, "tune")]),
                (1, 2):match(nearby)}
        tracks = ground._records(raw, source, data, "child", inherited={})
        self.assertEqual([p["rejected"]["reserved_pixel"] for p in pairs], [1, 1])
        self.assertEqual([p["measured"] for p in pairs], [0, 3])
        self.assertEqual([t["purpose"] for t in tracks.values()], ["check", "fit", "fit", "fit"])
        self.assertEqual(raw["supplement_conflicts"][0]["tracks"], ["G01_02_0001"])
        raw["schedule"]["guided"]["options"] = opts
        parent = cm.build(raw, {"min_pair":3}, None, [], lambda:None)
        self.assertEqual(control_inheritance.describe(parent)["tracks"], 4)
        forged = parent["overrides"]["G01_02_0001"]["measures"][1]
        forged.update(sample=31.1, line=31.1)
        with self.assertRaisesRegex(ValidationError, "跨用途"):
            control_inheritance.describe(parent)

    def test_replay_excludes_subpixel_alias_of_a_fit_or_final_check(self):
        old = cm.revise(self.net, self.manual)
        # Trial has an independently edited set. Keep one endpoint within
        # the same native pixel as the other version's reserved observation.
        trial = deepcopy(old)
        held = trial["overrides"][self.manual["track_id"]]
        held.update(purpose="tune", status="tune")
        for m in held["measures"]:
            m["sample"] += .1
            m["initial"][0] += .1
        with self.assertRaisesRegex(ValidationError, "调参"):
            joint_transfer.tune_tracks(old, trial, {k:{"prior":k} for k in range(3)})
