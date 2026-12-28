"""Small target sets, original pixel attribution and deduplicated scene costs."""
import base64
import struct
import zlib
from types import SimpleNamespace
import unittest

from planetary_workbench.selection_repair import Population
from planetary_workbench.selection_solver import Candidate,solve


def population(*counts,unmapped=0):
    data=base64.b64encode(zlib.compress(struct.pack("<"+"I"*len(counts),*counts)))
    grid=SimpleNamespace(w=len(counts),h=1,inside=(1<<len(counts))-1)
    return Population(data,grid,sum(counts)+unmapped)


class Targeted(unittest.TestCase):
    def test_larger_original_void_wins_equal_area_tie(self):
        q=population(2,24,unmapped=3)
        choices=[Candidate(("a",),95),Candidate(("b",),50)]
        result=solve(choices,dict(a=1,b=2),[],3,target=50,repair_population=q)
        self.assertEqual(result["scenes"],["b"])
        self.assertEqual(result["contributions"][0]["gain_pixels"],24)
        self.assertEqual(q.forecast(result,0,3),dict(total=29,covered=24,local=0,added=24,
                         recoverable=2,unmapped=3,unknown=0,insufficient=0,enumerated=4))

    def test_exact_repair_avoids_greedy_trap(self):
        masks=dict(a=0b001111,b=0b010011,c=0b101100,d=0b010000,e=0b100000)
        choices=[Candidate((s,),99 if s in ("d","e") else 80) for s in masks]
        q=population(1,1,1,1,1,1)
        self.assertEqual(len(solve(choices,masks,[],63)["scenes"]),3)
        result=solve(choices,masks,[],63,repair_population=q)
        self.assertEqual(set(result["scenes"]),{"b","c"})
        self.assertTrue(result["satisfied"])
        self.assertEqual(result["enumerated"],32)
        self.assertEqual(sum(g["gain_pixels"] for g in result["contributions"]),6)

    def test_shared_scene_and_repeated_support(self):
        masks=dict(a=1,b=3,c=2,d=3)
        choices=[Candidate(("a","b"),80),Candidate(("b","c"),80),Candidate(("b","d"),81)]
        q=population(3,15,6,2)
        result=solve(choices,masks,{"a","c"},15,prefer_local=True,budget=10,sizes=dict(b=10,d=13),
                     repair_population=q)
        self.assertEqual(set(result["scenes"]),{"a","b","c"})
        self.assertEqual(q.forecast(result,4,15)["unknown"],6)
        self.assertEqual(q.forecast(result,4,15)["insufficient"],2)
        result=solve(choices,masks,{"a","b","c","d"},15,repeat=2,prefer_local=True,repair_population=q)
        self.assertEqual(q.forecast(result,4,15)["local"],18)
        self.assertEqual(sum(g["gain_pixels"] for g in result["contributions"]),18)
        self.assertFalse(result["satisfied"])

    def test_per_exposure_overlap_locks_and_gaps(self):
        masks={"M101L":3,"M101R":3,"M102L":3}
        q=population(10,2)
        choices=[Candidate((s,),80) for s in masks]
        same=solve(choices[:2],masks,[],3,repeat=2,repair_population=q)
        self.assertFalse(same["satisfied"])
        self.assertEqual(sum(g["gain_pixels"] for g in same["contributions"]),0)
        locked=solve(choices,masks,[],3,locked=["M101L"],gap_ok=lambda b:b==3,repair_population=q)
        self.assertEqual(locked["scenes"],["M101L"])
        self.assertEqual(locked["enumerated"],0)

    def test_insufficient_budget_keeps_partial_support_distinct(self):
        q=population(12)
        result=solve([Candidate(("a",),90),Candidate(("b",),85)],dict(a=1,b=1),{"a"},1,repeat=2,
                     prefer_local=True,budget=0,sizes=dict(b=2),repair_population=q)
        self.assertEqual(result["scenes"],["a"])
        self.assertEqual(result["layers"],[1,0])
        self.assertFalse(result["satisfied"])
        forecast=q.forecast(result,0,1)
        self.assertEqual((forecast["covered"],forecast["recoverable"]),(0,12))
