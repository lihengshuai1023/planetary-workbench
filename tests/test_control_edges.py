"""Sparse scheduling, known versus unmeasured area, resumable branch checks."""
from types import SimpleNamespace
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import control_edges as edges,control_graph as graph,control_worker
from planetary_workbench.auditstate import atomic_json,fingerprint
from planetary_workbench.control_network import read_network,frozen_pair
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import now
from test_control_match import PREFIX,BUILD
from test_control_graph import scene
import test_control_network as existing


def polygon(x,z,lat=1):
    return dict(type="Polygon",coordinates=[[[x,lat],[z,lat],[z,lat+1],[x,lat+1],[x,lat]]])


class Schedule(unittest.TestCase):
    def test_bypass_connects_supported_branches_not_heldout_or_unknown_links(self):
        # Three well-supported triangles share scene 0. There is no
        # bridge edge, but losing that one scene splits three branches.
        links = [[0,i] for i in range(1,7)]+[[1,2],[3,4],[5,6]]
        evidence = {}
        for a in range(7):
            for b in range(a+1,7):
                t = 30 if [a,b] in links else 8 if (a,b) in [(2,3),(4,5)] else 0
                evidence[a,b] = dict(texture=t,nearby=t,interior=10,samples=1000)
        def plan(mode="bypass", **kw):
            return edges.schedule(7,dict(mode=mode,neighbors=2),{},
                support=evidence,sensors=["nac"]*7,**kw)
        baseline = plan("auto")
        self.assertEqual(baseline["possible"]["articulations"],[0])
        self.assertFalse(baseline["possible"]["weak_edges"])
        self.assertNotIn("bypass",baseline)
        first = plan()
        self.assertEqual(first["bypass"]["added"],2)
        self.assertEqual(first["bypass"]["after"]["articulations"],[])
        self.assertEqual([(p["left"],p["right"]) for p in first["pairs"] if p.get("bypass")],
                         [(2,3),(4,5)])
        for e in evidence.values():
            e["samples"]=0
        self.assertEqual(edges.planned(first),edges.planned(plan()))
        self.assertEqual(plan(edge_limit=baseline["count"]+1)["bypass"]["added"],1)
        self.assertEqual(plan(eligible=set(map(tuple,links)))["bypass"]["added"],0)

    def test_bypass_preserves_unsupported_manual_link_without_counting_it_as_evidence(self):
        plan=edges.schedule(4,dict(mode="bypass",neighbors=1,links=[[3,0]]),{},
                            textures={0:1,1:3,2:2,3:0})
        self.assertIn([0,3],edges.planned(plan))
        self.assertEqual(plan["possible"]["count"],1)
        self.assertEqual(plan["bypass"]["after"]["count"],2)
        self.assertEqual(plan["bypass"]["added"],0)

    def test_ortho_auto_retains_supported_cross_source_links_and_ignores_heldout_mask(self):
        sensors=["nac"]*8+["shadowcam"]*8
        support={}
        for a in range(16):
            for b in range(a+1,16):
                t=20 if sensors[a]==sensors[b] else 1 if b==a+8 else 0
                support[a,b]=dict(samples=1000,texture=t,interior=750,nearby=t)
        support[3,11].update(samples=0,texture=0,interior=0,nearby=2)
        support[2,10].update(texture=0,nearby=0)
        def planned(**opts):
            return edges.planned(edges.schedule(16,dict(neighbors=2,**opts),{},support=support,sensors=sensors))
        first=planned()
        self.assertIn([3,11],first)
        self.assertNotIn([2,10],first)
        for a in range(8):
            if a!=2:
                self.assertIn([a,a+8],first)
            self.assertTrue(any(a in p and p[1]<8 for p in first))
        self.assertNotIn([3,11],planned(mode="overlap"))
        self.assertIn([3,11],planned(mode="overlap",links=[[11,3]]))
        self.assertEqual(planned(mode="manual",links=[[10,2]]),[[2,10]])
        self.assertEqual(len(planned(mode="all")),120)
        for (a,b),ev in support.items():
            ev["samples"]+=a*100+b
        self.assertEqual(first,planned())

    def test_no_splicing_two_versions_or_counting_one_landmark_twice(self):
        from planetary_workbench.selection_bridges import measured_edges,topology
        def version(k):
            return dict(id=k,created_at=k,sha256=k*64)
        def state(k,a,b):
            return dict(id=k,versions=[version(k)],inputs=[dict(id=a),dict(id=b)])
        runs=[state("3","A","B"),state("2","B","C"),state("1","C","A")]
        def detail(tid,rid,vid):
            match=lambda code:[0,0,1,1,None,None,code,""]
            return dict(stale=False,images=next(r["inputs"] for r in runs if r["id"]==rid),
                        filters={"min_pair":2},pairs=[dict(left=0,right=1,
                        matches=[match("p"),match("p" if rid=="3" else "q")])])
        service=SimpleNamespace(control=SimpleNamespace(history=lambda tid:runs,detail=detail))
        hits={s:dict(available=True,id=s) for s in "ABC"}
        edges,source=measured_edges(service,"t",hits)
        self.assertEqual(source["run_id"],"2")
        self.assertEqual(edges,{("B","C"):2})
        self.assertEqual(topology(hits,edges)["count"],2)
        self.assertEqual(measured_edges(service,"t",hits,dict(run_id="1",version="1"))[0],{("A","C"):2})
        with self.assertRaises(ValidationError):
            measured_edges(service,"t",hits,dict(run_id="1",version="2"))
        self.assertEqual(measured_edges(service,"t",hits,"none"),({},None))

    def test_35_scenes_sparse_no_aoi_clipping_and_manual_exception(self):
        shapes={i:polygon(i,i+1.25) for i in range(35)}
        result=edges.schedule(35,dict(neighbors=2),shapes,textures={i:0 for i in range(35)})
        self.assertEqual(edges.planned(result),[[i,i+1] for i in range(34)])
        self.assertEqual(result["possible"]["count"],1)
        result=edges.schedule(35,dict(links=[[34,0]]),shapes)
        self.assertIn([0,34],edges.planned(result))
        self.assertFalse(result["possible"]["weak_edges"])
        self.assertEqual(result["statistics"]["manual"],1)

    def test_unknown_is_not_disjoint_and_budget_is_visible(self):
        result=edges.schedule(64,{}, {})
        self.assertEqual(len(result["unlocated"]),64)
        self.assertEqual(result["possible"]["count"],1)
        self.assertLessEqual(result["max_matches"]*result["count"],edges.MAX_ROWS)
        self.assertLess(result["count"],2016)
        self.assertEqual(edges.schedule(64,dict(mode="overlap"),{})["count"],0)
        for opts in [dict(mode="all"),dict(mode="manual"),dict(links=[[0,0]]),dict(links=[[2,64]]),
                     dict(links=[[True,0]]),dict(neighbors=33)]:
            with self.assertRaises(ValidationError):
                edges.schedule(64,opts,{})

    def test_polar_hole_and_cross_longitude(self):
        whole=polygon(177,-177,-89)
        hole=polygon(178,-178,-88.95)
        hole["coordinates"][0][2][1]=hole["coordinates"][0][3][1]=-88.1
        whole["coordinates"].append(hole["coordinates"][0][::-1])
        inside=polygon(179,-179,-88.75)
        inside["coordinates"][0][2][1]=inside["coordinates"][0][3][1]=-88.3
        result=edges.schedule(3,dict(mode="overlap"),{0:whole,1:inside,2:polygon(176,-179,-89)})
        self.assertNotIn([0,1],edges.planned(result))
        self.assertIn([0,2],edges.planned(result))
        self.assertEqual(result["unlocated"],[])

    def test_frozen_edge_validation_does_not_accept_a_missing_or_substituted_edge(self):
        raw=scene(4)
        raw["pairs"]=raw["pairs"][:2]
        graph.validate(raw,4,graph.options({}),[[0,1],[0,2]])
        for bad in ([[0,1]],[[0,1],[0,3]],[[0,1],[0,1]],[[0,1],[1,2],[0,2]]):
            with self.assertRaises(ValidationError):
                graph.validate(raw,4,graph.options({}),bad)


@unittest.skipUnless(PREFIX,"需要 GDAL 和 OpenCV")
class Recovery(unittest.TestCase):
    setUp=existing.NetworkServiceTests.setUp
    wait=existing.NetworkServiceTests.wait
    add=existing.NetworkServiceTests.add

    def test_resume_35_real_gdal_corrupt_edge_and_immutable_shards(self):
        self.s.dependencies.configure({"prefix":str(PREFIX),"isisdata":None})
        env=child_environment(PREFIX)
        env.update(HOME=str(self.root),TMPDIR=str(self.root),GDAL_PAM_ENABLED="NO")
        build=BUILD+"""
from osgeo import osr
s=osr.SpatialReference()
s.SetProjCS("Moon South")
s.SetGeogCS("Moon","Moon","Moon",1737400,0)
s.SetPS(-90,0,1,0,0)
for i in range(35):
    name=f"view-{i}.tif"
    save(name,np.roll(base[60:300,50:360],-i,axis=1))
    ds=gdal.Open(name,1)
    ds.SetProjection(s.ExportToWkt())
    ds.SetGeoTransform([10000+i*2,2,0,10000,0,-2])
    ds=None
"""
        subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",build],
                       cwd=self.root,env=env,check=True,timeout=50)
        ids=self.add(*(f"view-{i}.tif" for i in range(35)))
        body=dict(ids=ids,options=dict(features=500),connections=dict(mode="manual",links=[[i,i+1] for i in range(34)]))
        estimate=self.net.preview(self.tid,body)
        self.assertEqual(estimate["schedule"]["count"],34)
        self.assertEqual(estimate["schedule"]["unlocated"],[])
        with self.assertRaisesRegex(ValidationError,"重新预览"):
            self.net.start(self.tid,dict(body,reviewed="bad"))
        plan=self.net._plan(self.tid,body|dict(reviewed=estimate["reviewed"]))
        # A real run stopped precisely after independent edges have committed.
        ident=plan["id"]="0"*32
        run=self.db/"control"/self.tid/ident
        run.mkdir(parents=True)
        state={k:plan[k] for k in ("id","task_id","revision","options","filters")}
        state.update(status="queued",completed=0,total=105,versions=[],inputs=plan["images"],
                     created_at=now(),plan_sha256=fingerprint(plan))
        atomic_json(run/"plan.json",plan)
        atomic_json(run/"state.json",state)
        with patch.object(control_worker,"network_data",side_effect=control_worker.Cancelled):
            control_worker.execute(run,state["plan_sha256"])
        self.assertEqual(self.wait(ident)["status"],"cancelled")
        cached=run/"cache"/"pair-6-7.json"
        original=json.loads(cached.read_bytes())
        cached.write_text("damaged")
        restarted=self.net.retry(self.tid,ident)
        rid=restarted["id"]
        state=self.wait(rid)
        self.assertEqual(state["status"],"succeeded",state["message"])
        self.assertEqual(state["reused"],{"images":35,"pairs":33})
        self.assertEqual(cached.read_text(),"damaged")
        self.assertFalse((run.parent/rid/"cache").exists())
        source=run.parent/rid/"source"/"matches.json"
        raw=read_network(source,state["raw_sha256"])
        self.assertEqual(original,raw["pairs"][6])
        version=state["versions"][0]["id"]
        detail=self.net.detail(self.tid,rid,version)
        self.assertEqual(detail["summary"]["components"],[list(range(35))])
        self.assertEqual(len(detail["pairs"]),34)
        binding=dict(run_id=rid,version=version)
        self.assertTrue(frozen_pair(self.db,self.tid,binding,ids[:2])["matches"])
        with self.assertRaisesRegex(ValidationError,"没有直接量测"):
            frozen_pair(self.db,self.tid,binding,[ids[0],ids[34]])
        other=self.net.filter(self.tid,rid,dict(base_version=version,filters=dict(min_views=3),save=True))
        self.assertEqual(other["schedule"],detail["schedule"])
        folder=run.parent/rid/"versions"/version
        (folder/"edges"/"6-7.json").write_text("[]")
        with self.assertRaisesRegex(ValidationError,"已变化"):
            self.net.detail(self.tid,rid,version)
        self.assertEqual(self.net.detail(self.tid,rid,other["version"]),other)

