"""Tiny deterministic masks only, no connection to the archive or user tasks."""
from itertools import combinations
from random import Random
import unittest

from planetary_workbench import production_targets as targets, pair_geometry
from planetary_workbench.domain import ValidationError
from planetary_workbench.selection_solver import Candidate, solve, union, exposure
from planetary_workbench.selection_alternatives import substitutes, supplements


class Grid:
    inside=15
    def percent(self,bits):
        return 25*bits.bit_count()


class IndependentPairs(unittest.TestCase):
    def test_legacy_and_strict_goals(self):
        old=dict(targets.presets()["precise"]["values"])
        self.assertNotIn("repeat_basis",targets.validate(old))
        with self.assertRaises(ValidationError):
            targets.validate(dict(old,repeat_basis="bogus"))
        rec=dict(version=2,settings=targets.validate(dict(old,repeat_basis="disjoint")))
        self.assertEqual(pair_geometry.options({},rec)["repeat_basis"],"disjoint")
        opts=dict(mode="stereo")
        targets.selection_inputs(opts,rec)
        self.assertEqual((opts["repeat"],opts["repeat_basis"]),(2,"disjoint"))
        opts=dict(mode="single")
        targets.selection_inputs(opts,rec)
        self.assertNotIn("repeat_basis",opts)

    def test_shared_two_distinct_and_augmenting_path(self):
        entries=[Candidate(tuple(k),q) for k,q in (("ab",9),("ac",5),("bd",4))]
        masks=dict.fromkeys("abcd",15)
        ordinary=solve(entries[:2],masks,set(),15,repeat=2)
        self.assertTrue(ordinary["satisfied"])
        bad=solve(entries[:2],masks,set(),15,repeat=2,disjoint=True)
        self.assertFalse(bad["satisfied"])
        self.assertEqual((bad["reachable"],bad["layers"]),(0,[15,0]))
        good=solve(entries,masks,{"a","b","c"},15,repeat=2,disjoint=True)
        self.assertEqual({e.key for e in good["chosen"]},{"a+c","b+d"})
        self.assertEqual(good["layers"],[15,15])
        self.assertEqual(good["existing"],0)
        self.assertEqual(good["selected_local"],0)
        self.assertEqual(good["exclusive"]["d"],100)
        self.assertEqual(sum(g["gain"] for g in good["contributions"]),100)
        locked=solve(entries,masks,set(),15,repeat=2,disjoint=True,locked=["a+b"])
        self.assertEqual(len(locked["chosen"]),3)
        self.assertTrue(locked["satisfied"])
        self.assertEqual(locked["contributions"][0]["exclusive"],0)

    def test_partial_validity_nac_strips_and_three_layers(self):
        a,b="M110000009R","M110000009L"
        pairs=[Candidate((a,"c"),4),Candidate((b,"d"),3),Candidate(("e","f"),2,qualified=5),
               Candidate(("g","h"),1,qualified=4)]
        masks=dict.fromkeys([a,b,*"cdefgh"],15)
        self.assertEqual(union(pairs,masks,3,disjoint=True),[15,5,4])
        out=solve(pairs,masks,{},15,repeat=3,disjoint=True)
        self.assertEqual(out["layers"][-1],4)
        self.assertFalse(out["satisfied"])

    def test_masks_match_brute_force(self):
        rng=Random(551)
        masks=dict.fromkeys("abcdef",255)
        for _ in range(12):
            pairs=[Candidate(e,1,qualified=rng.randrange(256)) for e in rng.sample(list(combinations(masks,2)),7)]
            expected=[0]*3
            for i in range(1,4):
                for rows in combinations(pairs,i):
                    if len({exposure(s) for c in rows for s in c.scenes})!=2*i:
                        continue
                    coverage=255
                    for c in rows:coverage &= c.bits(masks)
                    expected[i-1]|=coverage
            self.assertEqual(union(pairs,masks,3,disjoint=True),expected)
            self.assertEqual(union(list(reversed(pairs)),masks,3,disjoint=True),expected)
            out=solve(pairs,masks,set(),255,repeat=3,disjoint=True)
            self.assertEqual(out["reachable"],expected[-1])
            self.assertEqual(out["layers"][-1],expected[-1])

    def test_backup_must_restore_independent_vote(self):
        masks=dict.fromkeys("abcde",15)
        pairs=[Candidate(tuple(k),q) for k,q in (("ab",10),("cd",9),("ac",8),("be",6))]
        result=solve(pairs,masks,set(),15,repeat=2,disjoint=True,locked=["a+b","c+d"])
        alternatives=substitutes(Grid(),result,pairs,masks,set(),{},set(),None,lambda:None)
        self.assertEqual([e["key"] for e in alternatives[0]["alternatives"]],["b+e"])
        result=solve(pairs,masks,{"a","b"},15,repeat=2,disjoint=True,locked=["a+b"],budget=0)
        self.assertEqual(result["layers"],[15,0])
        items=supplements(Grid(),result,pairs,masks,{"a","b"},{},set(),0,lambda:None)
        self.assertEqual({e["key"] for e in items},{"c+d"})

    def test_budget_exchange_escapes_greedy_and_honours_locks(self):
        masks=dict(a=15,b=19,c=44)
        entries=[Candidate((s,),1) for s in masks]
        opts=dict(sizes=dict.fromkeys(masks,10),budget=20)
        result=solve(entries,masks,set(),63,**opts)
        self.assertEqual(set(result["scenes"]),{"b","c"})
        self.assertTrue(result["satisfied"])
        self.assertEqual(result["exchange"]["after"],6)
        self.assertEqual(result["exchange"]["bytes"],[20,20])
        from unittest.mock import patch
        with patch("planetary_workbench.selection_exchange.EXCHANGE_BYTES",0):
            skipped=solve(entries,masks,set(),63,**opts)
            self.assertEqual(skipped["exchange"]["limit"],0)
            self.assertEqual(skipped["exchange"]["checked"],0)
        with patch("planetary_workbench.selection_exchange.LARGE_PLAN_LIMIT",1):
            bounded=solve(entries,masks,set(),63,**opts)
            self.assertTrue(bounded["exchange"]["bounded"])
            self.assertEqual(set(bounded["scenes"]),{"b","c"})
            self.assertIn("a",solve(entries,masks,set(),63,locked=["a"],**opts)["scenes"])
        result=solve(entries,masks,set(),63,locked=["a"],**opts)
        self.assertIn("a",result["scenes"])
        self.assertFalse(result["satisfied"])
        opts["sizes"]["b"]=None
        self.assertNotIn("b",solve(entries,masks,set(),63,**opts)["scenes"])

    def test_fusion_measurement_and_partition_limits(self):
        vals=dict(targets.presets()["precise"]["values"],coverage=60)
        snapshot=dict(targets=dict(version=1,settings=vals),images=[],steps=[dict(id="dem",kind="dem",label="DEM")],
                      grids=dict(output=dict(partition_scope=dict(tile_ids=["A"]))))
        hist=dict(pairs=[0,0,4],disjoint=[0,3,1],observations=[0,0,0,3,1])
        raster=dict(area_pixels=4,valid_pixels=4,resolution_m=1)
        completed=[dict(id="dem",result=dict(fusion=dict(stereo=raster,histogram=hist),raster=raster))]
        def check():
            data=targets.check(snapshot,completed)
            self.assertEqual(data["partition_ids"],["A"])
            return data["results"][0]
        self.assertTrue(check()["coverage_ok"])
        vals["repeat_basis"]="disjoint"
        self.assertFalse(check()["coverage_ok"])
        self.assertEqual(check()["repeat_coverage"],25)
        del hist["disjoint"]
        self.assertIsNone(check()["coverage_ok"])
        del completed[0]["result"]["fusion"]["histogram"]
        self.assertIsNone(check()["coverage_ok"])
