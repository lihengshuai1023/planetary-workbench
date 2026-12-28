"""Independent, original-coordinate fit support by scene and direct pair."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from planetary_workbench import control_measurements as cm, control_support as support
from planetary_workbench.domain import ConflictError, ValidationError
from test_control_measurements import network, draft
from test_joint_support import encoded


def show(net, scene=0, solved=None, **choices):
    return support.summarize(net, support.options(dict(index=scene, **choices), len(net["images"])), solved)


def measurement(net, j, scene, rejected=False):
    track = net["points"][j]
    _, x, y = track["measures"][scene]
    return dict(point_id=track["id"], product_id="ABC"[scene], sample_1based=x+1, line_1based=y+1,
                rejected=rejected, sample_residual_px=.3, line_residual_px=.4)


def cameras(net):
    return [dict(product_id=key, image_id=f["id"], samples=f["width"], lines=f["height"])
            for f, key in zip(net["images"], "ABC")]


class Support(TestCase):
    def test_farthest_empty_cell_is_inside_hull_and_unchanged_by_paging(self):
        net = network()[2]
        for point,(x,y) in zip(net["points"],[(0,0),(399,0),(399,399),(0,399),(0,1),(1,0)]):
            point["measures"][0][1:] = [x,y]
        f = show(net,divisions=8)["support"]
        self.assertEqual(f["interior"],dict(cell=27,distance=3,count=60))
        picks=show(net,divisions=8)["suggestions"]
        self.assertEqual(picks[0]["cell"],27)
        self.assertEqual(picks,show(net,divisions=8,cell=27)["suggestions"])
        self.assertTrue(1<len(picks)<=5)
        self.assertTrue(all(f["bins"][p["cell"]]==0 for p in picks))
        self.assertEqual(show(net,divisions=8,cell=27)["total"],0)
        for point in net["points"]:
            point["measures"][0][2]=10
        self.assertIsNone(show(net)["support"]["interior"])
        self.assertFalse(show(net)["suggestions"])

    def test_gaps_include_edges_and_use_nearest_pixel_centres(self):
        self.assertIsNone(support.gap([0., .5, 2., 3.], 4))
        self.assertEqual(support.gap([2, 2, 3, 4, 5, 5], 6),
                         dict(start=0, end=1, count=2, edge=True, pct=200/6))
        self.assertEqual(support.gap([0, 5.49, 6, 7], 8),
                         dict(start=1, end=4, count=4, edge=False, pct=50))
        self.assertEqual(support.gap([], 20)["pct"], 100)
        self.assertEqual(support.gap([1, 2], 5)["end"], 4)

    def test_collinear_and_sparse_hulls_do_not_fill_missing_areas(self):
        for pts in ([], [(3, 2)], [(1, 1), (2, 2), (2, 2), (5, 5)]):
            self.assertEqual(support.hull(pts)[1], 0)
        ring, area = support.hull([(0, 0), (5, 1), (5, 0), (1, 2), (0, 6), (5, 6), (0, 6)])
        self.assertEqual(set(ring), {(0, 0), (5, 0), (5, 6), (0, 6)})
        self.assertEqual(area, 30)
        net = network()[2]
        for p, (x, y) in zip(net["points"], [(0, 0), (0, 399), (399, 399), (399, 0), (0, 1), (0, 2)]):
            p["measures"][0][1:] = [x, y]
        result = show(net, divisions=8)
        f = result["support"]
        self.assertAlmostEqual(f["outside_pct"], 100*(1-399*399/400**2))
        self.assertEqual(f["occupied"], 4)
        self.assertEqual(f["bins"][0], 3)
        self.assertEqual(f["bins"][-1], 1)

    def test_triangle_is_one_point_and_holdout_data_do_not_leak(self):
        _, _, net = network()
        code = net["points"][0]["id"]
        edited = cm.revise(net, dict(draft(cm.record(net, code)), purpose="check"))
        second = edited["points"][0]["id"]
        edited = cm.revise(edited, dict(draft(cm.record(edited, second)), purpose="tune"))
        before = deepcopy(edited)
        result = show(edited)
        self.assertEqual(result["support"]["total"], 4)
        self.assertEqual(result["partners"], [(1, 4), (2, 4)])
        self.assertTrue(all(r["direct"] == [1, 2] for r in result["rows"]))
        self.assertFalse({code, second}.intersection(v["id"] for v in result["rows"]))
        self.assertEqual(edited, before)

    def test_only_original_direct_pairs_not_transitive_edges(self):
        net = network(chain=True)[2]
        self.assertEqual(show(net, 0)["partners"], [(1, 6)])
        self.assertEqual(show(net, 2, peer=0)["total"], 0)
        self.assertEqual(show(net, 0, peer=2)["support"]["line_gap"]["pct"], 100)
        self.assertEqual(show(net, 2, peer=1)["total"], 6)

    def test_solver_anchors_rejected_endpoints_and_unsubmitted(self):
        net = network()[2]
        # Track 0 loses B but retains A/C. Track 1 loses both peers of A.
        stream = [measurement(net, i, j, i == 0 and j == 1 or i == 1 and j != 0 or i == 2 and not j)
                  for i in range(4) for j in range(3)]
        values = support.residuals(net, cameras(net), encoded(stream), 8)
        solved = dict(residuals=values, groups=[dict(ids=[0, 1, 2], anchor=0)])
        result = show(net, solved=solved)
        self.assertEqual(result["anchor"], 0)
        self.assertEqual(result["counts"], dict(retained=2, rejected=1, unpaired=1, unused=2))
        self.assertEqual(result["original"]["total"], 6)
        self.assertEqual(result["support"]["total"], 2)
        self.assertEqual(result["residuals"]["rmse"], .5)
        self.assertEqual(result["rows"][0]["status"], "rejected")
        self.assertEqual(show(net, solved=solved, peer=1)["support"]["total"], 1)
        solved["groups"] = [dict(ids=[0, 1], anchor=0), dict(ids=[2], anchor=2)]
        self.assertEqual(show(net, solved=solved, peer=2)["support"]["total"], 0)
        self.assertEqual(show(net, solved=solved)["support"]["total"], 1)

    def test_per_measurement_rows_checked_individually_and_no_axis_swap(self):
        net = network()[2]
        first = measurement(net, 0, 0)
        c = cameras(net)
        for bad in (dict(point_id="x"), dict(product_id="X"), dict(rejected="N"),
                    dict(line_1based=10), dict(sample_1based=11), dict(sample_residual_px="NaN")):
            with self.subTest(bad), self.assertRaises(ValidationError):
                support.residuals(net, c, encoded([first | bad]), 1)
        for images, rows, n in ((c, [first]*2, 2), (c, [first], 0), (c[::-1], [first], 1)):
            with self.assertRaises(ValidationError):
                support.residuals(net, images, encoded(rows), n)

    def test_rank_rejected_and_retained_separately_and_require_same_solve(self):
        net = network()[2]
        first,second=(p["id"] for p in net["points"][:2])
        solved = dict(groups=[dict(ids=[0,1],anchor=0),dict(ids=[2],anchor=2)],
                      residuals={(first,0):(True,(1.,2.)),(first,1):(False,(4.,3.)),
                                 (first,2):(False,(9.,1.)),(second,0):(True,(3.,2.))})
        report=support.review_residuals(net,solved)
        self.assertEqual((report["rejected"],report["retained"]),(2,2))
        self.assertEqual([r["track"] for r in report["rows"]],[second,first,first,first])
        self.assertIsNone(report["rows"][2]["peer"])
        self.assertTrue(report["rows"][1]["anchor"])
        self.assertEqual(report["rows"][1]["peer"],1)
        self.assertEqual(support.review_residuals(net,solved,1)["rows"][0]["length"],5)
        for index in (True,3,-1):
            with self.assertRaises(ValidationError):
                support.review_residuals(net,solved,index)

    def test_cross_page_selection_does_not_change_profile(self):
        net = network()[2]
        net["points"] = [dict(id=str(i), measures=[[0, i%400, i//400], [1, 1, 1]]) for i in range(7000)]
        # Limit markers only. Cell totals and pages are based on the whole input.
        all_data = show(net, divisions=8)
        cell = show(net, divisions=8, cell=0, offset=support.PAGE)
        self.assertEqual(cell["support"], all_data["support"])
        self.assertLessEqual(len(all_data["markers"]), support.MARKERS)
        self.assertEqual(cell["total"], 900)
        self.assertEqual(len(cell["rows"]), support.PAGE)
        self.assertFalse({r["id"] for r in show(net, divisions=8, cell=0)["rows"]}.intersection(r["id"] for r in cell["rows"]))
        self.assertTrue(all(r["sample"] < 50 for r in cell["rows"]))

    def test_request_bounds_and_camera_version(self):
        for bad in ([], {}, {"index": True}, {"index": -1}, {"index": 3}, {"index": 0, "peer": 0},
                    {"index": 1, "cell": 256}, {"index": 0, "offset": 1}, {"index": 0, "divisions": 64}):
            with self.subTest(bad), self.assertRaises(ValidationError):
                support.options(bad, 3)
        net = network()[2]
        binding = dict(run_id=net["run_id"], version=net["version"], solution_sha256="b"*64, id="a"*32)
        body = dict(base_version=net["version"], index=0, binding=binding)
        with (patch("planetary_workbench.control_network._state"),
              patch("planetary_workbench.control_network._version", return_value=(net, "sha")),
              patch("planetary_workbench.joint_adjustment._work"),
              patch("planetary_workbench.joint_adjustment._read", return_value=(binding, {"network_sha256":"other"})),
              self.assertRaises(ConflictError)):
            support.inspect(Mock(), "task", net["run_id"], body)


class Connectivity(TestCase):
    def test_two_ends_and_rejections_change_single_cell_risk(self):
        from planetary_workbench.control_connectivity import compare
        net=network(chain=True)[2]
        for j,p in enumerate(net["points"]):
            p["measures"][0][1:]=[30*j,10]
            p["measures"][1][1:]=[5+j if j<3 else 30*j,10]
        ids=[p["id"] for p in net["points"]]
        solved=dict(groups=[dict(ids=[0,1,2],anchor=1)],cameras=[dict(sensor="nac")]*3,
                    residuals={(k,i):(i==0 and k==ids[0],(0.,0.)) for k in ids for i in range(3)})
        data=compare(net,solved)
        self.assertEqual(data["original"]["links"][0]["cluster"],dict(index=1,cell=0,count=3))
        self.assertNotIn("cluster",data["adjusted"]["links"][0])
        self.assertEqual(show(net,1,peer=0,solved=solved)["support"]["bins"][0],2)

    def test_critical_tracks_are_not_independent_links(self):
        from planetary_workbench.control_connectivity import _stage
        triangle = {(0,1): ["p"], (0,2): ["p"], (1,2): ["p"]}
        g = _stage(3, triangle, 4)
        self.assertEqual((g["points"], g["critical"], g["repeated"]), (1, 1, 1))
        self.assertEqual(g["weak_edges"], [])
        self.assertTrue(all(p["critical"] == 1 for p in g["links"]))
        self.assertTrue(all(p["sole_track"]=="p" and p["split_sizes"]==[1,1,1] for p in g["links"]))
        double = _stage(3, {k:["p","q"] for k in triangle}, 4)
        self.assertEqual((double["critical"], double["points"]), (0, 2))
        chain = _stage(4, {(0,1):["p","q"], (1,2):["r"]}, 4)
        self.assertEqual(chain["weak_edges"], [(0,1),(1,2)])
        self.assertEqual(chain["articulations"], [1])
        self.assertFalse(chain["scenes"][3]["degree"])
        self.assertEqual(chain["critical"], 1)
        self.assertEqual(chain["links"][0]["split_sizes"], [2,1])
        self.assertIsNone(chain["links"][0]["sole_track"])

    def test_direct_residuals_exclude_rejections_and_separate_solves(self):
        from planetary_workbench.control_connectivity import _fit_evidence
        edges={(0,1):["a","b","c","d"],(0,2):["b"],(1,3):["c"],(2,4):["d"]}
        active={(0,1):["a","b"]}
        solved=dict(groups=[dict(ids=[0,1,3]),dict(ids=[2])],residuals={
            ("a",0):(False,(.3,.4)), ("a",1):(False,(.1,0)),
            ("b",0):(False,(0,0)), ("b",1):(False,(3,4)),
            ("c",0):(True,(1000,2)), ("c",1):(False,(1,3)), ("c",3):(True,(3,2)),
            ("d",0):(False,(0,0))})
        g=dict(links=[dict(left=0,right=1,points=2)])
        _fit_evidence(edges,active,g,solved)
        e=g["links"][0]
        self.assertEqual((e["rejected"],e["unused"]),(1,1))
        self.assertEqual(e["fit"],dict(median_px=2.75,p90_px=5,max_px=5,track="b",index=1))
        split,rejected,absent=g["lost"]
        self.assertEqual((split["split_solve"],rejected["rejected"],absent["absent"]),(1,1,1))
        self.assertFalse(any("fit" in row for row in g["lost"]))

    def test_split_track_removed_as_one_and_no_cross_group_shortcut(self):
        from planetary_workbench.control_connectivity import critical_links
        # A rejection leaves two disconnected pieces of p. Neither is a
        # graph bridge, yet losing the one physical point breaks this cycle.
        links = {(0,1):["p"], (2,3):["p"], (0,2):["r"], (1,3):["s"]}
        self.assertEqual(critical_links(4, links), {(0,1):"p", (2,3):"p"})
        # Split solves, redundant support in only the second component.
        self.assertEqual(critical_links(5, {(0,1):["p"], (2,3):["p"], (2,4):["a"], (3,4):["b"]}),
                         {(0,1):"p"})

    def test_manual_repair_and_solver_removal_change_single_link(self):
        from planetary_workbench.control_connectivity import compare
        net = network(chain=True)[2]
        net["pairs"][0].update(failed=True, manual_count=6)
        before = deepcopy(net)
        g = compare(net)
        self.assertIsNone(g["adjusted"])
        self.assertEqual(g["original"]["edges"], 2)
        self.assertEqual(g["original"]["critical"], 0)
        self.assertFalse(show(net, 0)["unique_links"])
        ids = [p["id"] for p in net["points"]]
        solved = dict(groups=[dict(ids=[0,1,2], anchor=1)],
                      cameras=[dict(sensor=k) for k in ("nac","nac","shadowcam")],
                      residuals={(k,i):(i==1 and k!=ids[0],(.2,.3)) for k in ids for i in range(3)})
        a = compare(net, solved)["adjusted"]
        self.assertEqual(a["critical"], 1)
        self.assertEqual(a["points"], 1)
        self.assertTrue(a["scenes"][1]["anchor"])
        row = show(net, 0, solved, peer=1)
        self.assertEqual(row["unique_links"], 1)
        self.assertEqual(row["rows"][0]["id"], ids[0])
        self.assertTrue(row["markers"][0][-1])
        solved["groups"] = [dict(ids=[0,1], anchor=0)]
        r = compare(net, solved)["adjusted"]
        self.assertEqual((r["edges"],r["components"]), (1, [[0,1],[2]]))
        self.assertEqual(show(net, 1, solved, peer=2)["unique_links"], 0)
        self.assertEqual(net, before)

    def test_scene_summary_matches_original_view_across_groups_and_singletons(self):
        from planetary_workbench.control_connectivity import compare
        net = network(chain=True)[2]
        ids = [p["id"] for p in net["points"]]
        net["points"].append(dict(id="ground", measures=[[2, 2.0, 3.0]]))
        net["overrides"] = {"ground": dict(ground=dict(kind="xyz")), ids[0]: dict(status="check")}
        values = {(key, i): (key == ids[1] and i == 0, (1.1*i, .5)) for key in ids for i in range(3)}
        values["ground", 2] = False, (1.0, .25)
        del values[ids[-1], 1]
        solved = dict(groups=[dict(ids=[0, 1], anchor=1), dict(ids=[2], anchor=2)],
                      cameras=[dict(sensor="nac")]*3, residuals=values)
        views = compare(net, solved)
        self.assertEqual(views["adjusted"]["scenes"][2]["support"]["total"], 1)
        for stage in ("original", "adjusted"):
            for i, scene in enumerate(views[stage]["scenes"]):
                item = scene["support"]
                report = show(net, i, solved if stage == "adjusted" else None)
                for field in ("total", "occupied", "line_gap", "column_gap", "outside_pct"):
                    self.assertEqual(item[field], report["support"][field])
                if stage == "adjusted":
                    for field in ("counts", "residuals"):
                        self.assertEqual(item[field], report[field])

    def test_graph_query_rejects_partial_measurement_view_and_stale_binding(self):
        net = network()[2]
        graph = dict(view="network", base_version=net["version"])
        with (patch("planetary_workbench.control_network._state"),
              patch("planetary_workbench.control_network._version", return_value=(net, "sha")),
              patch("planetary_workbench.control_network._stale", return_value=True)):
            query = lambda **kw: support.inspect(Mock(), "task", net["run_id"], graph|kw)
            self.assertTrue(query()["stale"])
            for field in (dict(peer=2), dict(index=0), dict(cell=2), dict(binding={})):
                with self.subTest(field), self.assertRaises(ValidationError):
                    query(**field)

