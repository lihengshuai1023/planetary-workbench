"""Readback of two independent trials. Never reuse an adjusted run as its own baseline."""
from copy import deepcopy
import unittest

from planetary_workbench.production import summary
from planetary_workbench.trial_baseline import context, hint


def trial(adjusted):
    ids = ["left", "right"]
    sites = dict(extent=[1, 2, 33, 34], windows=[[3, 7, 42, 58], [2, 4, 42, 63]], zone="center")
    tools = dict(campt=[1, 2], stereo=[3, 4])
    opts = dict(bundle=adjusted, image_ids=ids, mode="dem", auto_margin=512, resolution_m=2,
                trial=dict(methods=["asp_bm"], width_m=32, zone="center"))
    snap = dict(images=[dict(id=i) for i in ids], environment=dict(tools=tools), version="0.25.1",
                options=opts, reference=None, grids=dict(dem=[1, 2]), region=[1, 2, 4, 5])
    steps = [dict(kind="camera", result=dict(label_sha256=v*64, camera_method="attached",
                                             sampling=dict(status="measured", points=[[3, 4]]))) for v in "ab"]
    steps.append(dict(kind="trial_site", result=dict(site=sites)))
    if adjusted:
        tools.update(bundle_adjust=[5, 6], crop=[8, 9])
        steps.append(dict(kind="bundle", result={}))
    item = dict(success=True, method="asp_bm", relative_adjustment=adjusted, windows=deepcopy(sites["windows"]),
                algorithm="asp_bm", alignment="affineepipolar", mapping=None,
                cloud={"intersection_m": dict(p95=.3 if adjusted else 4)})
    steps.append(dict(kind="trial", result=dict(trial=item)))
    return dict(status="succeeded", completed=steps, task_id="T", revision=2, snapshot=snap,
                invalid_steps={}, input_hashes={"left": "a"*64, "right": "b"*64})


class TrialReadback(unittest.TestCase):
    def test_label_needs_no_snapshot_but_readback_does(self):
        before, after = trial(False), trial(True)
        untouched = deepcopy(after)
        self.assertFalse(summary(before)["trial_bundle"])
        self.assertTrue(summary(after)["trial_bundle"])
        self.assertEqual(summary(before)["trial_window"], summary(after)["trial_window"])
        self.assertTrue(context(before)["trial_context"])
        self.assertEqual(context(after), context(before))
        self.assertEqual(untouched, after)
        del after["snapshot"]
        self.assertTrue(summary(after)["trial_bundle"])
        self.assertEqual(context(after), {})

    def test_compare_same_inputs_camera_grid_settings_and_methods(self):
        original = context(trial(False))
        for path, value in [
            (("task_id",), "new"), (("revision",), 3),
            (("snapshot","region"), [1, 2, 4, 6]), (("snapshot","grids","dem"), [1, 3]),
            (("snapshot","options","auto_margin"), 513), (("snapshot","options","resolution_m"), 4),
            (("snapshot","options","image_ids"), ["right", "left"]),
            (("snapshot","environment","tools","stereo"), [1, 5]),
            (("completed",0,"result","sampling","points"), [[2, 4]]),
            (("completed",1,"result","label_sha256"), "a"*64),
            (("input_hashes","right"), "a"*64), (("snapshot","reference"), {"id": 1}),
            (("completed",-1,"result","trial","alignment"), "local_epipolar"),
            (("completed",2,"result","site","extent"), [1, 4, 33, 36]),
        ]:
            with self.subTest(path=path):
                changed = trial(True)
                target = changed
                for key in path[:-1]:target = target[key]
                target[path[-1]] = value
                self.assertNotEqual(context(changed), original)

    def test_missing_or_incompatible_evidence(self):
        for key, value in [
            ("status", "failed"), ("invalid_steps", {"trial": "missing"}),
            ("completed", []), ("input_hashes", {"left": "a"*64}),
        ]:
            self.assertFalse(context(dict(trial(True), **{key:value})))
        for option in [dict(bundle=False),dict(camera_solution={}),dict(pairs=[]),
                       dict(control_network={}),dict(mode="camera"),dict(trial={"zones":["center","weak"]})]:
            run = trial(True)
            run["snapshot"]["options"].update(option)
            self.assertFalse(context(run), option)
        for key, value in [("success",False),("windows",None),("relative_adjustment",None)]:
            run = trial(False)
            run["completed"][-1]["result"]["trial"][key] = value
            self.assertFalse(hint(run))
            self.assertFalse(context(run))
        run = trial(True)
        run["completed"].append(deepcopy(run["completed"][2]))
        self.assertFalse(hint(run))
        self.assertFalse(context(run))
        self.assertNotIn("trial_window",summary(dict(status="succeeded",completed=[None])))
