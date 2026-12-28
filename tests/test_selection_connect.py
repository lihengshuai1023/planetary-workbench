"""Offline coverage and tie-network planning on tiny synthetic grids."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import selection_bridges as bridges
from planetary_workbench.selection_connect import refine
from planetary_workbench.selection_solver import Candidate,solve

try:
    from shapely import box
except ImportError:
    box=None


@unittest.skipUnless(box,"需要 Shapely")
class Connections(unittest.TestCase):
    def report(self,chosen,edges,polygons,*,anchors="",costs=None,budget=None,capacity=None):
        costs=costs or {}
        names=set(chosen)|set(anchors)|set(costs)|set(polygons)|set("".join(edges))
        rows={s:dict(id=s) for s in sorted(names)}
        hits={s:dict(available=s not in costs) for s in rows}
        grid=SimpleNamespace(area=box(-1,-1,20,4))
        observed={tuple(sorted(edge)):count for edge,count in edges.items()}
        plan=bridges.propose(grid,rows,chosen,hits,observed,0,locks=set(anchors),costs=costs,
                             geometries=polygons,automatic=True)
        return bridges.connect(plan,chosen,set(anchors),names-set(costs),costs,budget,capacity=capacity)

    def test_two_measured_routes_precede_unverified_direct_shortcut(self):
        plan=self.report("ABC",dict(AX=8,BX=10,BY=7,CY=6),dict.fromkeys("ABC",box(0,0,1,1)))
        self.assertEqual(set(plan["recommended"]),{"X","Y"})
        self.assertEqual(plan["with_controls"]["count"],1)
        net=plan["connection"]
        self.assertEqual((net["before"],net["measured"],net["pending"],net["remaining"]),(3,1,0,0))
        self.assertEqual([(p["before"],p["after"]) for p in net["routes"]],[(3,2),(2,1)])
        self.assertEqual(sorted(n for route in net["routes"] for _,_,n in route["links"]),[6,7,8,10])

    def test_partial_anchor_budget_unknown_and_free_links(self):
        polygons={s:box(i,0,i+1.5,1) for i,s in enumerate("AXBYC")}
        for budget,y,expect,blocked in [(30,20,["Y"],[]),(29,20,[],["budget"]),(30,None,[],["unknown_size"])]:
            with self.subTest(budget=budget,y=y):
                plan=self.report("ABC",{},polygons,anchors="X",costs=dict(X=10,Y=y),budget=budget)
                net=plan["connection"]
                self.assertEqual(plan["recommended"],expect)
                self.assertEqual(net["blocked"],blocked)
                self.assertEqual(net["remaining"],int(not expect))
                self.assertEqual(net["measured"],4)
                self.assertEqual(plan["with_controls"]["count"],4+len(expect))
                self.assertEqual(net["pending"],4 if expect else 2)
                self.assertEqual((net["downloads"],net["bytes"]),(2,30) if expect else (1,10))
                self.assertTrue(all(n is None for route in net["routes"] for _,_,n in route["links"]))
        limited=self.report("ABC",{},polygons,capacity=1)
        self.assertEqual(limited["connection"]["blocked"],["capacity"])

    def test_shared_middle_scene_charged_once_and_failed_chain_never_split(self):
        def route(path):
            return dict(path=list(path),scenes=list(path[1:-1]),required_m=12)
        analysis=dict(measured_pairs=[],possibilities=[],chains=[route("AXYB"),route("BXYC")])
        for budget,count,remaining in [(29,0,2),(30,2,0)]:
            plan=bridges.connect(analysis,"ABC",set(),set("ABC"),dict(X=10,Y=20),budget)
            net=plan["connection"]
            self.assertEqual((len(net["routes"]),net["remaining"]),(count,remaining))
            self.assertEqual(net["bytes"],30 if count else 0)
            self.assertEqual(len(plan["recommended"]),count)
            if count:
                self.assertEqual(net["routes"][1]["downloads"],0)
                self.assertEqual(net["pending"],5)

    def test_first_cheap_bridge_must_not_spend_the_only_complete_route_budget(self):
        analysis=dict(measured_pairs=[],possibilities=[
            dict(scene=s,components=len(ends),links=list(ends),required_m=2)
            for s,ends in [("X","AB"),("Y","ABC")]])
        plan=bridges.connect(analysis,"ABC",set(),set("ABC"),dict(X=3,Y=8),8)
        self.assertEqual(plan["recommended"],["Y"])
        self.assertEqual(plan["connection"]["compared"],3)
        self.assertEqual(plan["connection"]["remaining"],0)
        self.assertEqual(plan["with_controls"]["count"],4)

    def optimize(self,pool,masks,links,*,locked=(),repeat=1,disjoint=False,budget=0,costs=None):
        costs=costs or {}
        edges={tuple(sorted(e)):10 for e in links}
        local=set(masks)-set(costs)
        def analyze(names):
            return self.report(names,dict.fromkeys(links,10),{},costs=costs,budget=budget)
        changes={}
        def exchange(chosen,forced,evaluate):
            revised,report=refine(chosen,forced,evaluate,analyze=analyze,candidates=pool,masks=masks,
                anchors=set(),local=local,edges=edges,sizes=costs,budget=budget,strategy="local",
                scene_count=len(masks),poll=lambda:None)
            changes.update(report)
            return revised
        result=solve(pool,masks,local,15,locked=locked,strategy="local",repeat=repeat,disjoint=disjoint,
                     refine_network=exchange,budget=budget,sizes=costs)
        return result,changes

    def test_primary_replacement_and_per_cell_restrictions(self):
        options=[Candidate((s,),10-i) for i,s in enumerate("ABC")]
        for lock,cost,qualified,expected in [((),{},12,"AC"),(("B",),{},12,"AB"),((),{"C":1},12,"AB"),
                                              ((),{},10,"AB"),((),{},8,"AB")]:
            with self.subTest(lock=lock,cost=cost,qualified=qualified):
                pool=[*options[:2],Candidate(("C",),8,qualified=qualified)]
                r,change=self.optimize(pool,dict(A=3,B=12,C=15),["AC"],locked=lock,costs=cost)
                self.assertEqual(set(r["scenes"]),set(expected))
                self.assertEqual(r["layers"],[15])
                self.assertEqual(r["exclusive"],dict.fromkeys(expected,50))
                self.assertEqual(change["added"],["C"] if expected=="AC" else [])

    def test_pair_exchange_updates_gains_shared_input_and_disjoint_support(self):
        pool=[Candidate(tuple(k),10-i,qualified=3 if k=="AB" else 12) for i,k in enumerate(("AB","BC","BD"))]
        r,change=self.optimize(pool,dict.fromkeys("ABCD",15),["AB","BD"],locked=["A+B"])
        self.assertEqual(change["removed"],["B+C"])
        self.assertEqual(change["added"],["B+D"])
        self.assertEqual(r["exclusive"],dict(A=50,B=100,D=50))
        self.assertEqual([g["gain"] for g in r["contributions"]],[50,50])
        self.assertEqual([g["locked"] for g in r["contributions"]],[True,False])
        self.assertTrue(all(g["shared"]==["B"] for g in r["contributions"]))
        pairs=[Candidate(tuple(k),10-i) for i,k in enumerate(("AB","CD","BD"))]
        result,change=self.optimize(pairs,dict.fromkeys("ABCD",15),["AB","BD"],locked=["A+B"],
                                    repeat=2,disjoint=True)
        self.assertEqual(change["added"],[])
        self.assertEqual(result["layers"],[15,15])
        self.assertEqual(result["exclusive"],dict.fromkeys("ABCD",100))

    def test_zero_core_local_bridge_kept_in_snapshot_and_not_counted_as_mapping(self):
        import test_effective_selection as fixture
        from planetary_workbench.selection_apply import saved
        f=fixture.MaskTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        samples=list(fixture.examples(5))
        f.sid=fixture.search(f.svc,f.tid,samples)["id"]
        names=[s["identifier"][:-1] for s in samples]
        upper=f.half & ((1<<(f.grid.w*f.grid.h//4))-1)
        for i,(scene,bits) in enumerate(zip(names,(upper,0,f.half^upper,0,f.whole^f.half))):
            f.local(i)
            f.mask(scene,bits)
        geometries={s:box(i,0,i+1.5,1) for i,s in enumerate(names)}
        with patch.object(bridges,"footprints",return_value=geometries):
            # These peripheral contacts lie inside the region's excluded hole.
            narrow=f.recommend(auto_bridge=True,budget=0,min_effective=1)
            self.assertEqual(narrow["plans"][0]["bridges"]["connection"]["remaining"],2)
            proposal=f.recommend(auto_bridge=True,budget=0,min_effective=1,rim_m=100)
        result=proposal["plans"][0]
        self.assertEqual((result["coverage"],result["images"],result["count"],result["downloads"]),(100,3,5,0))
        self.assertEqual(result["bridges"]["connection"]["pending"],4)
        self.assertGreater(result["bridges"]["connection"]["required_m"],0)
        controls=[v for v in result["items"] if v["roles"]==["桥接"]]
        self.assertEqual({v["scene"] for v in controls},set(names[1::2]))
        self.assertTrue(all(not v["exclusive"] for v in controls))
        with patch.object(fixture.archive,"discover",side_effect=AssertionError("本地影像不应访问归档")):
            applied=f.apply(proposal)
            reopened=saved(f.svc,f.tid,version=applied["version"])
        self.assertEqual(len(reopened["input_ids"]),5)
        self.assertEqual(reopened["pending"],[])
        self.assertEqual(reopened["snapshot"]["bridges"],result["bridges"])
        self.assertEqual(reopened["groups"],result["groups"])
        json.dumps(reopened,allow_nan=False)

    def test_pair_exchange_publishes_final_maps_and_preserves_locked_pair(self):
        import test_effective_selection as fixture
        from planetary_workbench.selection_apply import saved
        f=fixture.MaskTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        samples=list(fixture.examples(4))
        samples[3]["sub_spacecraft_longitude"]=-.6
        f.sid=fixture.search(f.svc,f.tid,samples)["id"]
        a,b,c,d=names=[s["identifier"][:-1] for s in samples]
        for i,(scene,bits) in enumerate(zip(names,(f.half,f.whole,f.whole^f.half,f.whole^f.half))):
            f.local(i)
            f.mask(scene,bits)
        options=dict(mode="stereo",locked=[a+"+"+b],budget=0)
        original=f.recommend(**options)
        old=original["plans"][0]["groups"]
        alternative=next(s for s in [c,d] if s not in old[1]["scenes"])
        geometries=dict.fromkeys((a,b,alternative),box(-202,-100,-101,0))
        with patch.object(bridges,"footprints",return_value=geometries):
            proposal=f.recommend(auto_bridge=True,**options)
        result=proposal["plans"][0]
        changed=result["groups"]
        self.assertEqual(changed[0],old[0])
        self.assertEqual(set(changed[1]["scenes"]),{b,alternative})
        self.assertEqual(result["bridges"]["exchange"]["removed"],[old[1]["key"]])
        self.assertEqual(result["bridges"]["connection"]["remaining"],0)
        self.assertEqual(result["layers"],original["plans"][0]["layers"])
        def preview(data,key):
            return f.svc.smart.pair_map(f.tid,f.sid,dict(token=data["token"],key=key))
        self.assertEqual(preview(original,old[1]["key"]),preview(proposal,changed[1]["key"]))
        with patch.object(fixture.archive,"discover",side_effect=AssertionError("本地影像不应访问归档")):
            version=f.apply(proposal)["version"]
            reopened=saved(f.svc,f.tid,version=version)
        self.assertEqual(reopened["groups"],changed)
        self.assertEqual(reopened["snapshot"]["bridges"],result["bridges"])
