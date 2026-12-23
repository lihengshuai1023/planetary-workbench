import tempfile
import unittest
from pathlib import Path

from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore
from planetary_workbench.selection_solver import Candidate, solve


def reference_sizes(a):
    todo = set(zip(*a.nonzero()))
    sizes = []
    while todo:
        stack = [todo.pop()]
        size = 0
        while stack:
            i, j = stack.pop()
            size += 1
            for cell in ((i+1,j), (i-1,j), (i,j+1), (i,j-1)):
                if cell in todo:
                    todo.remove(cell)
                    stack.append(cell)
        sizes.append(size)
    return sizes


class Holes(unittest.TestCase):
    def test_streaming_matches_flood_fill(self):
        import numpy as np
        from planetary_workbench.coverage_metrics import GapCounter
        rng = np.random.default_rng(23)
        for p in [0, .3, .51, .7, .95, 1]:
            for _ in range(10):
                gap = rng.random((32, 39)) < p
                sizes = reference_sizes(gap)
                counter = GapCounter()
                for strip in np.array_split(gap, 6):
                    counter.feed(strip)
                self.assertEqual(counter.largest, max(sizes,default=0))
                self.assertEqual(counter.pixels, int(gap.sum()))
                self.assertEqual(counter.report(1.5)["largest_gap_m2"], counter.largest*2.25)

    def test_selection_sites_do_not_cross_holes_or_diagonal_contacts(self):
        import numpy as np
        from planetary_workbench.coverage_metrics import largest_components
        rng=np.random.default_rng(171)
        for p in [0,.2,.6,.9,1]:
            a=rng.random((21,26))<p
            count,sites=largest_components(a)
            sizes=sorted(reference_sizes(a),reverse=True)
            self.assertEqual(count,len(sizes))
            self.assertEqual([int(item.sum()) for item in sites],sizes[:5])
            covered=np.zeros_like(a)
            for site in sites:
                self.assertFalse((site&(~a|covered)).any())
                self.assertEqual(len(reference_sizes(site)),1)
                covered|=site
        a=np.eye(8,dtype=bool)
        count,sites=largest_components(a,3)
        self.assertEqual(count,8)
        self.assertTrue(all(site[i,i] for i,site in enumerate(sites)))

    def test_gap_after_target_and_pruning(self):
        items = [Candidate((k,),10) for k in 'abc']
        masks = dict(a=0b11110000,b=0b0010,c=0b0100)
        opts = dict(gap_ok=lambda bits: (bits & 0b0110) != 0)
        plan = solve(items, masks, [], 255, target=50, **opts)
        self.assertTrue(plan['satisfied'])
        self.assertEqual(len(plan['chosen']),2)
        self.assertFalse(solve(items[:1], masks, [], 255, target=50, **opts)['satisfied'])

class TargetVersions(unittest.TestCase):
    def setUp(self):
        from planetary_workbench import production_targets as goals
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(Path(folder.name))
        self.tid = self.store.create_task({"name":"试算"})["id"]
        self.goals = goals
        self.settings = goals.presets()["standard"]["values"]

    def test_versions_isolated_and_checked(self):
        other = self.store.create_task({"name":"另一任务"})["id"]
        record = self.goals.save(self.store,self.tid,dict(version=0,settings=self.settings))
        self.assertEqual(record["version"],1)
        stale = dict(version=0,settings=None)
        with self.assertRaises(ConflictError):
            self.goals.save(self.store,self.tid,stale)
        self.assertEqual(self.goals.get(self.store, other)["version"],0)
        with self.assertRaises(ValidationError):
            self.goals.freeze(self.store,other,1)
        self.goals.save(self.store,self.tid,dict(version=1,settings=None))
        reopened=TaskStore(self.store.data_dir)
        self.assertIsNone(self.goals.get(reopened,self.tid)["settings"])
        self.assertEqual(record,self.goals.freeze(reopened,self.tid,1))

    def test_estimates_and_limits(self):
        for args in [dict(repeat=True),dict(coverage=float("nan")),dict(fills=["patch"]),
                     dict(budget=-1),dict(max_gap_m2=-3),dict(horizontal_m=0),dict(dem_m=False)]:
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self.goals.validate(self.settings|args)
        values = dict(self.settings, vertical_m=7, budget=0, seconds_per_mpx=3.2)
        record = self.goals.save(self.store,self.tid,dict(version=0,settings=values))
        opts = dict(mode="precision", target=99, precision=dict(disparity=.6))
        self.goals.selection_inputs(opts,record)
        self.assertEqual(opts["target"],95)
        self.assertEqual(opts["precision"]["rmse"],7)
        self.assertEqual(opts["budget"],0)
        snapshot = dict(options={"mode":"dem"}, budget={}, warnings=[],targets=record,
                        images=[dict(samples=1000,lines=5000)])
        self.goals.predict(snapshot)
        self.assertEqual(snapshot["budget"]["estimated_seconds"],16)

