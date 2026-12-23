"""同名点合并、筛选和手工排除。无需科研环境。"""
import copy
import itertools
import unittest

from planetary_workbench import control_graph as graph
from planetary_workbench.domain import ValidationError
from planetary_workbench.workflow import plan


def candidate(n, other=None, ratio=.45, error=.4):
    to = n if other is None else other
    return [n, to, n*50+2, 10, to*50+2, 10, ratio, error]


def scene(count=2, size=6):
    images = [dict(name=f"{i}.cub", width=400, height=400, features=8) for i in range(count)]
    pairs = [dict(left=i, right=j, model="affine", matrix=[[1,0,0], [0,1,0], [0,0,1]],
                  matches=[candidate(k) for k in range(size)]) for i,j in itertools.combinations(range(count), 2)]
    return dict(algorithm="test", images=images, pairs=pairs)


class ControlGraphTests(unittest.TestCase):
    def test_three_is_reserved_for_guided_measurements(self):
        with self.assertRaises(ValidationError):
            graph.build(scene(), {"min_pair":3})
        with self.assertRaises(ValidationError):
            graph.filters({"min_pair":2}, 2, guided=True)
        self.assertEqual(graph.filters({"min_pair":3}, 2, guided=True)["min_pair"],3)

    def test_merge_cycles_conflicts_islands_and_quality(self):
        raw = scene(4)
        for pair in raw["pairs"]:
            if pair["right"] == 3:
                pair.update(matches=[candidate(0, error=None)], matrix=None)
            if (pair["left"], pair["right"]) == (0, 2):
                pair["matches"] = [candidate(i,(i+1)%2 if i<2 else i, ratio=.6) for i in range(6)]
        graph.validate(raw, 4, graph.options({}))
        first = graph.build(raw, {"min_pair":4, "min_views":3})
        info = first["summary"]
        self.assertEqual((info["points"], info["measures"], info["kept"]), (6,18,16))
        self.assertEqual(info["components"], [[0,1,2],[3]])
        self.assertEqual(first["pairs"][1]["rejected"], {"同景量测冲突":2})
        self.assertEqual(first["pairs"][2]["rejected"], {"未能拟合几何模型":1})
        self.assertEqual(info["rms_px"], .4)
        self.assertEqual(first["images"][0]["coverage"], 9.38)
        self.assertFalse(info["connected"])
        self.assertEqual(first, graph.build(raw, first["filters"]))
        self.assertTrue(all([m[0] for m in p["measures"]] == [0,1,2] for p in first["points"]))

    def test_pruning_cascades_after_minimum_views(self):
        raw = scene(3, 5)
        raw["pairs"][1]["matches"] = []
        raw["pairs"][2]["matches"] = [candidate(k) for k in range(2,7)]
        self.assertEqual(graph.build(raw, {"min_pair":4})["summary"]["points"], 7)
        result = graph.build(raw, {"min_pair":4, "min_views":3})
        self.assertFalse(result["points"])
        self.assertEqual(result["summary"]["components"], [[0],[1],[2]])
        self.assertEqual(result["pairs"][0]["rejected"], {"观测景数不足":2, "像对支持不足":3})
        self.assertIsNone(result["summary"]["median_px"])

    def test_hand_removal_does_not_refill_and_survives_regrade(self):
        raw = scene()
        rows = raw["pairs"][0]["matches"]
        rows.extend([[6,6,7,10,7,10,.55,.2], candidate(0,ratio=.6), candidate(1,error=5),
                     candidate(2,ratio=.92)])
        base = dict(graph.build(raw, {"cell_limit":1, "min_pair":4}), version="v1")
        self.assertEqual(base["pairs"][0]["rejected"],
                         {"网格过密":1,"重复量测":1,"几何偏差过大":1,"近邻比过高":1})
        selected = rows[0][2:6]
        code = base["pairs"][0]["matches"][0][6]
        before = copy.deepcopy(base)
        filtered = dict(graph.build(raw, base["filters"], base, [code]), version="v2")
        self.assertEqual(base, before)
        self.assertEqual(filtered["summary"]["points"], 5)
        self.assertEqual(filtered["pairs"][0]["matches"][0][7], "手动排除")
        self.assertEqual(filtered["pairs"][0]["matches"][6][7], "网格过密")
        rebuilt = graph.build(raw, {"cell_limit":2, "min_pair":4}, filtered)
        self.assertEqual(rebuilt["summary"]["points"], 6)
        self.assertFalse(any(r[:4]==selected and r[6] for r in rebuilt["pairs"][0]["matches"]))
        self.assertEqual(rebuilt["summary"]["excluded"], 1)
        for limits, codes in ((base["filters"],[code,code]),(base["filters"],["wrong"]),({},[code])):
            with self.assertRaises(ValidationError):
                graph.build(raw, limits, base, codes)

    def test_bounds_and_feature_consistency(self):
        for opts in ({"features":True},{"other":4},{"tolerance":float("nan")},{"model":"unknown"}):
            with self.assertRaises(ValidationError):
                graph.options(opts)
        for opts in ({"ratio":float("inf")},{"min_pair":4.5},{"min_views":4},{"cell_limit":-1}):
            with self.assertRaises(ValidationError):
                graph.filters(opts, 3)
        for index, value in [(0,-1),(2,400),(4,-1),(5,11),(6,1.01),(7,float("nan"))]:
            raw = scene(3)
            raw["pairs"][1]["matches"][0][index] = value
            with self.assertRaises(ValidationError):
                graph.validate(raw, 3, graph.options({}))
        raw = scene()
        raw["pairs"][0].pop("matrix")
        with self.assertRaises(ValidationError):
            graph.validate(raw, 2, graph.options({}))

    def test_workflow_separates_control_and_multi_image_adjustment(self):
        result = plan({"goal":"stereo_dem"}, [], {"tools":[]})
        nodes = {step["id"]:step for step in result["nodes"]}
        self.assertEqual(nodes["control_filter"]["panel"], "control-panel")
        self.assertEqual(nodes["seeding"]["execution_status"], "separate_run")
        self.assertEqual(nodes["bundle"]["execution_status"], "separate_run")
        self.assertEqual(nodes["bundle"]["panel"], "control-panel")
