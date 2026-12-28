"""Defect-to-measurement navigation, using tiny immutable ledgers and no camera tools."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from planetary_workbench import result_control as rc, joint_support
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.polar_rectangle import lonlat
from test_joint_support import row, encoded, CAMERAS


def south():
    _,proj,wkt,_=polar_projection("south")
    return dict(extent=[-100,-100,100,100],resolution_m=10,width=20,height=20,
                radius_m=1737400,proj=proj,wkt=wkt)


class Location(unittest.TestCase):
    def test_only_retained_direct_edges_both_ends_and_original_frame(self):
        def mark(code,left,right,cameras="AB",**changes):
            return dict(row(code,lonlat(*left,"south"),lonlat(*right,"south"),purpose="fit",cameras=cameras),
                        fit_submitted=True)|changes
        rows=[mark("out",[-30,0],[30,0]),mark("inside",[-5,2],[4,-3],cameras="BA"),
              mark("not_sent",[1,1],[2,2],fit_submitted=False),
              mark("unused",[1,1],[2,2],rejected=True),mark("indirect",[3,0],[0,2]),
              mark("hold",[0,0],[1,1],purpose="check"),mark("tune",[1,0],[0,1],purpose="tune"),
              mark("unlocated",[0,1],[1,1],adjusted_dx_m="",adjusted_dy_m="")]
        records=joint_support._records(encoded(rows),CAMERAS,
                    dict(group="all",purpose="fit",scope="all",focus=[]),submitted_fit=True)
        links={(0,1):{r["point_id"] for r in rows}-{"indirect"},(0,2):["indirect"]}
        found=rc.nearest(records,links,south(),[9,9,2,2],{0,1})
        self.assertEqual([a["track"] for a in found["markers"]],["inside","out"])
        self.assertEqual(found["inside"],1)
        self.assertEqual(found["markers"][0]["adjusted"],(-3,-4))
        self.assertAlmostEqual(found["markers"][1]["distance"],20)
        with self.assertRaisesRegex(ValidationError,"坐标系"):
            rc.nearest([],links,south()|dict(radius_m=6378137),[9,9,2,2],set())

    def test_component_and_different_seam_versions(self):
        a,b=[dict(id=x,run_id=x,version="v") for x in "AB"]
        comps=[dict(binding=q,indices=[i,i+1],network_sha256=str(i)) for i,q in [(0,a),(2,b)]]
        g=dict(id="ab",indices=[2,3],camera_id="B")
        s=dict(images=[dict(id=x) for x in "abcd"],camera_solution=dict(components=comps),groups=[g])
        self.assertEqual(rc.scope(s,"ab",[]),(b,"2",["c","d"],[]))
        with self.assertRaises(ValidationError):
            rc.scope(s|dict(groups=[dict(g,indices=[0,3])]),"ab",[])
        dom=dict(ortho_bindings=[a,b],scenes=[dict(step=x,camera_id=x,product=x) for x in "AB"])
        with self.assertRaisesRegex(ValidationError,"不同相机"):
            rc.scope(dom,None,["A","B"])
        self.assertEqual(rc.scope(dom,None,["B"]),(b,None,[],["B"]))

    def test_guided_locations_reject_edits_ambiguity_and_old_plan(self):
        from test_joint_orthos import proposal,grid
        original=proposal()
        pair=tuple(original["scenes"])
        points=[dict(index=i,source="guided",active=True,sample=a,line=b,initial=[a,b])
                for i,(a,b,*_) in zip(pair,original["native"])]
        track=dict(origin="record",measures=points,evidence=original,purpose="fit")
        schedule=dict(guided=dict(source="record",run="frozen",terrain="terrain"))
        with TemporaryDirectory() as wd:
            path=Path(wd)
            plan=dict(guided=dict(run_sha256="record",run="frozen",terrain=dict(sha256="terrain"),
                                  grid=grid()|dict(proj=south()["proj"])))
            atomic_json(path/"plan.json",plan)
            state=dict(plan_sha256=fingerprint(plan))
            def locate(**changes):
                net=dict(overrides={"track":track|changes},schedule=schedule)
                return list(rc.guided_rows(path,state,net,{pair:["track"]}))
            rows=locate()
            self.assertEqual(len(rows),1)
            self.assertNotEqual(*rows[0]["coords"])
            hit=rc.nearest(rows,{pair:["track"]},south(),[10,0,3,1],set(pair))
            self.assertEqual(hit["inside"],1)
            self.assertEqual(locate(purpose="check"),[])
            self.assertEqual(locate(measures=points+[points[1]]),[])
            self.assertEqual(locate(measures=[points[0],dict(points[1],sample=9)]),[])
            plan["guided"]["terrain"]["sha256"]="other"
            atomic_json(path/"plan.json",plan)
            with self.assertRaisesRegex(ValidationError,"构网正射"):
                locate()

    def test_frozen_point_lookup_and_tamper(self):
        with TemporaryDirectory() as wd,patch.object(rc.network,"_stale",return_value=False):
            root=Path(wd)
            tid,rid,vid,sid=(c*32 for c in "abcd")
            run=root/"control"/tid/rid
            work=run/"solutions"/sid
            version=run/"versions"/vid
            version.mkdir(parents=True)
            (work/"output").mkdir(parents=True)
            # A missing middle camera must not renumber the right endpoint.
            ims=[dict(id=c,width=10,height=12,sha256=c*64) for c in "AXB"]
            net=dict(run_id=rid,task_id=tid,version=vid,images=ims,
                     points=[dict(id="P1",measures=[[0,2,3],[2,4,5]])],
                     pairs=[dict(left=0,right=2,matches=[[2,3,4,5,0,0,"P1",""]])])
            sha=rc.network.write_network(version/"network.json",net)
            atomic_json(run/"state.json",dict(id=rid,task_id=tid,status="succeeded",versions=[dict(id=vid,sha256=sha)]))
            rows=[dict(point_id="P1",product_id=c,sample_1based=3+i*2,line_1based=4+i*2,
                       sample_residual_px=0,line_residual_px=0,rejected=False) for i,c in enumerate("AB")]
            coords=[dict(row("P1",[0,-90],[10,-89.9999],purpose="fit"),fit_submitted=True)]
            exports={}
            for name,raw in (("measurements.csv",encoded(rows)),("residuals.csv",encoded(coords))):
                (work/"output"/name).write_bytes(raw)
                exports[name]=sha256(raw).hexdigest()
            cameras=[dict(index=i,image_id=c,product_id=c,samples=10,lines=12,input_sha256=c*64)
                     for i,c in enumerate("AXB")]
            plan=dict(id=sid,cameras=cameras)
            atomic_json(work/"plan.json",plan)
            ids=dict(task_id=tid,id=sid,run_id=rid,version=vid,network_sha256=sha)
            sol=dict(ids,groups=[dict(anchor=0,ids=[0,2])],excluded=[1],cameras=cameras[::2],exports=exports,
                     plan_sha256=fingerprint(plan),diagnostics=dict(fit_residuals_px=dict(n=2)))
            atomic_json(work/"solution.json",sol)
            atomic_json(work/"state.json",dict(ids,status="succeeded",solution_sha256=fingerprint(sol)))
            ref=dict(run_id=rid,id=sid,version=vid,solution_sha256=fingerprint(sol))
            snap=dict(camera_solution=dict(binding=ref,network_sha256=sha),images=ims)
            book=SimpleNamespace(path=root/"production"/tid/"run",tid=tid,snap=snap,verify=Mock(),
                                 grids=dict(output=south()),layer=lambda key:dict(grid="output"))
            view=Mock()
            view.books.get.return_value=book
            args=dict(version="version",layer="dem/product",window=[9,9,2,2],group=None,steps=[])
            answer=rc.request(view,tid,"run",args)
            self.assertEqual((answer["inside"],answer["markers"][0]["track"]),(1,"P1"))
            self.assertEqual(answer["markers"][0]["edge"],(0,2))
            self.assertEqual(answer["origin"]["network_sha256"],sha)
            with self.assertRaises(ValidationError):
                rc.request(view,tid,"run",args|dict(window=[19,19,2,2]))
            (work/"output"/"residuals.csv").write_bytes(b"changed")
            with self.assertRaisesRegex(ValidationError,"已变化"):
                rc.request(view,tid,"run",args)
