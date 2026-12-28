"""Only checked raw stereo records may support a ray-separation cue."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from planetary_workbench import stereo_geometry as geo


def sample(adjusted=False):
    records = []
    stages = []
    def step(kind, ident, deps, data, files=None, **props):
        stages.append(dict(kind=kind, id=ident, dependencies=deps, **props))
        records.append(dict(id=ident, kind=kind, result=data, files=files or []))
        return records[-1]

    cameras = ["camera-01", "camera-02"]
    for i, sid in enumerate(cameras):
        scale = 0.95 + .125 * i
        points = [dict(sample=x, line=y, sample_resolution_m=scale, line_resolution_m=.8)
                  for y in (1, 51, 101, 151, 201) for x in (1, 26, 51, 76, 101)]
        info = dict(status="measured", requested=25, measured=25, points=points,
                    max_resolution_m=scale, min_resolution_m=.8)
        step("camera", sid, [], dict(sampling=info, raster={"width": 101, "height": 201}), index=i)
    tools = {k: "1.0" for k in ("point2dem", "stereo", "stereo_tri")}
    if adjusted:
        step("bundle", "bundle", cameras, {}, [dict(role=r, sha256=s*64)
             for r,s in (("left_adjust", "d"), ("right_adjust", "e"))])
        tools.update(crop="1.0", bundle_adjust="1.0")
    err = .1 if adjusted else 5
    cloud = dict(inside_points=90, region_cells=15,
                 intersection_m=dict(count=90, mean=err, median=err, p95=err*1.5))
    data = dict(relative_adjustment=adjusted, algorithm="asp_bm", alignment="affineepipolar",
                windows=[[0, 3, 91, 145], [1, 1, 95, 133]], cloud=cloud)
    st = step("stereo", "stereo", ["bundle"] if adjusted else cameras, data)
    dem = step("dem", "dem", ["stereo"], {"raster": {"area_pixels": 15}})
    images = [dict(id=i, samples=101, lines=201) for i in ("a", "b")]
    opts = dict(mode="stereo_dom", matching="asp_bm", bundle=adjusted, image_ids=["a","b"],
                windows=None, auto_margin=1024, dem_resolution_m=5, resolution_m=2)
    snap = dict(task_id="t", revision=1, options=opts, steps=stages, region={"a": 1},
                grids={"width": 4}, images=images, environment=dict(tools=tools))
    rid = ("a" if adjusted else "b") * 32
    state = dict(task_id="t", id=rid, revision=1, input_hashes={"a": "1"*64, "b": "2"*64},
                 status="succeeded", completed=records)
    # Image/calibration and bundle entries are not in the map index.
    return SimpleNamespace(snap=snap, state=state, rid=rid, tid="t", invalid=[],
                           steps={"dem": dem, "stereo": st}, verify=Mock())


def geometry(a, b=None):
    views = SimpleNamespace(books=SimpleNamespace(get=Mock(return_value=b)))
    return geo.inspect(views, a, a.steps["dem"], b.rid if b else None)


class StereoGeometry(TestCase):
    def test_same_setup_both_directions(self):
        a, b = sample(), sample(True)
        self.assertEqual(geo.menu_key(a.state), geo.menu_key(b.state))
        left, right = geometry(a,b), geometry(b,a)
        self.assertTrue(left["review"])
        self.assertFalse(right["review"])
        self.assertEqual(left["pixel_m"], 1.075)
        self.assertEqual(left["peer"]["median_m"], right["median_m"])
        self.assertEqual(right["peer"]["id"], a.rid)
        b.verify.assert_called_once_with()
        a.verify.assert_called_once_with()
        # Both sides can use parallel stereo instead of the single process.
        for book in (a,b):
            tools = book.snap["environment"]["tools"]
            tools["parallel_stereo"] = tools.pop("stereo")
        self.assertIn("peer", geometry(a,b))

    def test_local_mgm_keeps_instrument_geometry_separate_from_affine_mgm(self):
        def mgm(adjusted, local):
            book = sample(adjusted)
            book.snap["options"]["matching"] = "local_mgm" if local else "asp_mgm"
            book.steps["stereo"]["result"].update(algorithm="asp_mgm", mapping=None,
                alignment="local_epipolar" if local else "affineepipolar")
            tools = book.snap["environment"]["tools"]
            tools["parallel_stereo"] = tools.pop("stereo")
            return book
        a,b,aff = mgm(False,True),mgm(True,True),mgm(True,False)
        self.assertEqual(geo.menu_key(a.state),geo.menu_key(b.state))
        self.assertEqual(geometry(a)["matching"],"local_mgm")
        self.assertEqual(geometry(aff)["matching"],"asp_mgm")
        self.assertNotEqual(geo.menu_key(a.state),geo.menu_key(aff.state))
        self.assertEqual(geometry(a,b)["peer"]["id"],b.rid)
        self.assertEqual(geometry(b,a)["peer"]["id"],a.rid)
        self.assertNotIn("peer",geometry(a,aff))
        self.assertNotIn("peer",geometry(aff,a))
        for opt,algorithm,alignment,mapping in (
                ("asp_mgm","asp_mgm","local_epipolar",None),
                ("local_mgm","asp_mgm","affineepipolar",None),
                ("asp_bm","asp_bm","local_epipolar",None),
                ("map_mgm","asp_mgm","none",{}),
                ("local_mgm","asp_mgm","local_epipolar",{"resolution_m":2}),
                ("local_mgm","local_mgm","local_epipolar",None)):
            with self.subTest(opt=opt,algorithm=algorithm,alignment=alignment):
                book = mgm(False,True)
                book.snap["options"]["matching"]=opt
                book.steps["stereo"]["result"].update(algorithm=algorithm,alignment=alignment,mapping=mapping)
                self.assertIsNone(geometry(book))

    def test_menu_separates_output_grids_not_outcomes(self):
        a,b=sample(),sample(True)
        for record in (a,b):
            record.steps["dem"]["result"]["raster"].update(resolution_m=5,width=5,height=3,projection="Moon")
        b.steps["dem"]["result"]["raster"].update(valid_pixels=14,coverage_percent=93)
        self.assertEqual(geo.menu_key(a.state),geo.menu_key(b.state))
        for change in (dict(resolution_m=8),dict(width=6),dict(projection="Other")):
            with patch.dict(b.steps["dem"]["result"]["raster"],change):
                self.assertNotEqual(geo.menu_key(a.state),geo.menu_key(b.state))
        with patch.dict(b.steps["dem"]["result"]["raster"],{"area_pixels":15},clear=True):
            self.assertEqual(geo.menu_key(a.state).partition(":")[0],geo.menu_key(b.state))
            self.assertIn("peer",geometry(a,b))
            with patch.dict(b.snap["options"],dem_resolution_m=8):
                self.assertNotIn("peer",geometry(a,b))
        def mosaic(book,res):
            record=dict(kind="mosaic",id="dom",result=dict(raster=dict(
                resolution_m=res,width=10,height=8,area_pixels=75,projection="Moon")))
            book.state["completed"].append(record)
            return record["result"]["raster"]
        dom=mosaic(b,2)
        self.assertNotEqual(geo.menu_key(a.state),geo.menu_key(b.state))
        mosaic(a,2)
        self.assertEqual(geo.menu_key(a.state),geo.menu_key(b.state))
        dom["resolution_m"]=4
        self.assertNotEqual(geo.menu_key(a.state),geo.menu_key(b.state))

    def test_first_verified_opposite_run_only(self):
        for adjusted in (True,False):
            for invalid in ("grid","stale","camera","missing","same","valid"):
                with self.subTest(adjusted=adjusted,invalid=invalid):
                    a,b=sample(adjusted),sample(not adjusted)
                    newer=sample(adjusted if invalid=="same" else not adjusted)
                    newer.rid=newer.state["id"]="c"*32
                    if invalid=="grid": newer.snap["options"]["dem_resolution_m"]=8
                    if invalid=="stale": newer.verify.side_effect=ValueError("stale")
                    if invalid=="camera": newer.invalid=["camera-01"]
                    books={b.rid:b,newer.rid:newer}
                    if invalid=="missing": del books[newer.rid]
                    get=Mock(side_effect=lambda task,key:books[key])
                    view=SimpleNamespace(books=SimpleNamespace(get=get))
                    proof=dict(vertical=[],incomplete=[])
                    selected=newer if invalid=="valid" else b
                    with patch("planetary_workbench.height_pair.first_pair") as paired:
                        result=geo.inspect(view,a,a.steps["dem"],[newer.rid,b.rid,"d"*32],evidence=proof)
                    self.assertEqual(result["peer"]["id"],selected.rid)
                    selected.verify.assert_called_once_with()
                    self.assertEqual(get.call_args_list,[call(a.tid,newer.rid)]+([] if selected is newer else [call(a.tid,b.rid)]))
                    paired.assert_not_called()
                    self.assertNotIn("heights", result)

    def test_peer_hints_are_bounded_and_validated_before_lookup(self):
        from planetary_workbench import result_assessment as qa
        from planetary_workbench.domain import ValidationError
        a=sample()
        view=Mock()
        rid="c"*32
        for bad in ([],True,{},[rid,None],[rid,rid],[rid,"bad"],[c*32 for c in "12345"]):
            q=dict(steps=["dem"],status="succeeded",attempt=None,updated_at=None,stereo_peer=bad)
            with self.subTest(bad=bad),self.assertRaises(ValidationError):
                qa.assess(view,a,q)
            self.assertEqual(geo.inspect(view,a,a.steps["dem"],bad),geometry(a))
        view.books.get.assert_not_called()

    def test_small_or_skewed_distribution(self):
        for count,mean,median,flag in ((29,5,5,False), (30,2.15,2.15,True),
                                      (30,2,5,False), (30,6,2,False), (45,.005,0,False)):
            with self.subTest(count=count, mean=mean, median=median):
                a = sample()
                cloud = a.steps["stereo"]["result"]["cloud"]
                cloud["inside_points"] = count
                cloud["intersection_m"].update(count=count, mean=mean, median=median)
                self.assertIs(geometry(a)["review"], flag)

    def test_invalid_input_or_incomplete_sampling(self):
        for problem in ("few", "bad", "duplicate", "shift", "extrema", "count", "p95",
                        "hash", "revision", "same", "invalid", "trial", "control", "bundle",
                        "fusion", "kind", "scope", "wrong_id", "algorithm", "mismatch"):
            with self.subTest(problem=problem):
                a = sample(True)
                camera = a.state["completed"][0]["result"]["sampling"]
                st = a.steps["stereo"]["result"]
                opts = a.snap["options"]
                if problem=="few": camera["measured"] -= 1
                if problem=="bad": camera["points"][0]["sample_resolution_m"] = float("nan")
                if problem=="duplicate": camera["points"][0] = camera["points"][1]
                if problem=="shift": camera["points"][1]["line"] = 9
                if problem=="extrema": camera["max_resolution_m"] = .8
                if problem=="count": st["cloud"]["inside_points"] = 80
                if problem=="p95": st["cloud"]["intersection_m"]["p95"] = .05
                if problem=="hash": a.state["input_hashes"]["b"] = "x"
                if problem=="revision": a.snap["revision"] += 1
                if problem=="same": a.state["completed"].append(a.state["completed"][0])
                if problem=="invalid": a.invalid = ["stereo"]
                if problem=="trial": opts["trial"] = {}
                if problem=="control": a.snap["control_network"] = {"run": "abc"}
                if problem=="bundle": a.state["completed"][2]["files"].pop()
                if problem=="fusion": a.steps["dem"]["result"]["fusion"] = {"mode":"weighted"}
                if problem=="kind": a.snap["steps"][0]["kind"] = "calibrate"
                if problem=="scope": st["windows"] = None
                if problem=="wrong_id": a.state["id"] = "d"*32
                if problem=="algorithm": st["algorithm"] = "custom"
                if problem=="mismatch": st["relative_adjustment"] = False
                self.assertIsNone(geometry(a))

    def test_stale_or_different_peer_cannot_change_warning(self):
        for problem in ("tools", "pixel", "task", "rev", "input", "region", "margin",
                        "hash", "stale", "unreadable", "camera", "grid", "dem", "same"):
            with self.subTest(problem=problem):
                a,b = sample(), sample(True)
                if problem=="tools": b.snap["environment"]["tools"]["point2dem"] += "1"
                if problem=="pixel": b.snap["options"]["resolution_m"] = 4
                if problem=="task": b.tid = "q"
                if problem=="rev": b.snap["revision"] = 3
                if problem=="input": b.snap["images"][0]["id"] = "q"
                if problem=="region": b.snap["region"]["a"] = 4
                if problem=="margin": b.snap["options"]["auto_margin"] = 384
                if problem=="hash": b.state["input_hashes"]["b"] = "f"*64
                if problem=="stale": b.verify.side_effect = ValueError("stale")
                if problem=="unreadable": b.state["status"] = "failed"
                if problem=="camera": b.state["completed"][1]["result"]["new"] = True
                if problem=="grid": b.snap["grids"]["width"] += 1
                if problem=="dem": b.steps.pop("dem")
                if problem=="same": b = a
                self.assertEqual(geometry(a,b), geometry(a))

    def test_full_or_manual_scopes_require_same_windows(self):
        for scope in (None, [[0, 3, 91, 145], [1, 1, 95, 133]]):
            a,b = sample(), sample(True)
            for r in (a,b):
                r.snap["options"].pop("auto_margin")
                r.snap["options"]["windows"] = scope
                r.steps["stereo"]["result"]["windows"] = scope
            self.assertIn("peer", geometry(a,b))
            b.steps["stereo"]["result"].pop("windows")
            self.assertNotIn("peer", geometry(a,b))

