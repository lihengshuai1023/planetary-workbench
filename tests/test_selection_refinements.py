"""Tiny in-memory grids. No archive access."""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import selection_bridges as bridges
from planetary_workbench.selection_verify import Forecast
from planetary_workbench.selection_solver import Candidate,solve
from planetary_workbench.selection_quality import Evidence

try:
    import numpy as np
    from shapely import box
except ImportError:
    np = None


@unittest.skipIf(np is None, "需要 NumPy 与 Shapely")
class Priority(unittest.TestCase):
    def setUp(self):
        self.grid=SimpleNamespace(n=4,indices=np.arange(4),x=np.arange(4)+.5,
            y=np.full(4,.5),bytes=1,area=box(0,0,4,1),inside=15,forward=None)

    def forecast(self,opts,unknown,masks,polys):
        rows={s:dict(id=s,resolution_m=1) for s in set(unknown)|set(masks)}
        return Forecast(self.grid,rows,set(unknown),masks,set(),dict.fromkeys(rows,{}),
                        dict(mask="mask",**opts),set(),lambda **_:None,polys,{})

    def test_repeat_changes_sampling_order(self):
        footprints=dict(A=box(0,0,3,1),B=box(0,0,3,1),C=box(3,0,4,1))
        for repeat,expected in [(1,["B","C","A"]),(2,["B","A","C"])]:
            with self.subTest(repeat=repeat):
                f=self.forecast(dict(mode="single",repeat=repeat),"ABC",{},footprints)
                self.assertEqual(f.batch(0)["ids"],expected)

    def test_disjoint_prefers_second_nonsharing_pair(self):
        f=self.forecast(dict(mode="stereo",repeat=2,repeat_basis="disjoint"),"CDE",
                        {"A":15,"B":15},dict.fromkeys("CDE",self.grid.area))
        f.pair("A","C",100,20,1)
        f.pair("D","E",50,20,1)
        self.assertEqual(f.batch(0,chosen=[Candidate(("A","B"),1)])["ids"][:2],["D","E"])

    def test_narrow_complement_survives_high_score_partners_in_same_area(self):
        # Six high-scoring partners cover only the already covered first three
        # cells. The seventh would help check the single remaining gap.
        for order in ("ABCDEFG","GABCDEF"):
            f=self.forecast(dict(mode="stereo",repeat=1),"UV",
                            dict(dict.fromkeys("ABCDEFH",7),G=8),dict.fromkeys("UV",self.grid.area))
            for s in order:
                f.pair(s,"U",100 if s!="G" else 40,20,1)
            f.pair("H","V",110,20,1)
            self.assertEqual(f.batch(7)["ids"][0],"U")
            self.assertLessEqual(len(f.best["U"]),6)

    def test_quality_only_on_the_gap_and_missing_information(self):
        evidence=Evidence(self.grid,3)
        for key,area in (("B",3),("C",12)):
            evidence.record(key,dict(texture=area,signal=area,noisy=15^area,directional=0))
        result=solve([Candidate((s,),20) for s in "ABC"],dict(A=3,B=15,C=15),set(),15,
                     strategy="quality",locked=["A"],ranking=evidence)
        self.assertEqual(result["scenes"],["A","C"])
        self.assertEqual(result["layers"],[15])
        self.assertNotIn("local_quality",result["contributions"][0])
        detail=result["contributions"][1]["local_quality"]
        self.assertEqual((detail["samples"],detail["texture"],detail["risk"]),(2,1,0))
        self.assertNotIn("light",detail)
        e=Candidate(("B","C"),1)
        self.assertEqual(evidence.assess(e,15)["texture"],0)
        self.assertEqual(evidence.assess(e,15)["risk"],1)
        evidence.add_light("B",3,3)
        self.assertNotIn("light",evidence.assess(e,15))
        evidence.add_light("C",15,1)
        self.assertEqual(evidence.assess(e,15)["preferred"],.25)

    def test_small_ranking_budget_keeps_exact_coverage(self):
        evidence=Evidence(self.grid,5000,limit=1)
        evidence.record("A",dict(signal=15))
        r=solve([Candidate(("A",),1)],dict(A=7),set(),15,ranking=evidence)
        self.assertEqual(r["layers"],[7])
        self.assertTrue(r["contributions"][0]["local_quality"]["sampled"])

    def test_budget_refinement_does_not_reward_quality_on_an_already_covered_area(self):
        evidence=Evidence(self.grid,3)
        for key,area in (("B",3),("C",12)):
            evidence.record(key,dict(texture=area,signal=area,noisy=15^area,directional=0))
        options=dict(strategy="quality",locked=["A"],ranking=evidence,sizes=dict.fromkeys("ABC",1),budget=2)
        r=solve([Candidate(("A",),20),Candidate(("B",),22),Candidate(("C",),20)],
                dict(A=3,B=15,C=15),set(),15,**options)
        self.assertGreater(r["exchange"]["checked"],0)
        self.assertEqual(r["scenes"],["A","C"])
        self.assertEqual(r["contributions"][1]["local_quality"]["samples"],2)

    def test_per_run_solar_mask_from_the_second_ortho_group(self):
        from test_production_rasters import PREFIX,run_gdal
        from planetary_workbench.production_grid import polar_projection
        from planetary_workbench.archive_files import attrs
        from planetary_workbench.production import digest
        from planetary_workbench.selection_quality import local_lighting
        if not PREFIX:
            self.skipTest("需要 GDAL 科研环境")
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            work=base/"production"/"task"/"second"/"results"/"ortho-1"
            work.mkdir(parents=True)
            _,proj,wkt,_=polar_projection("south")
            grid=dict(width=4,height=1,extent=[0,0,4,1],resolution_m=1,wkt=wkt,proj=proj)
            self.grid.proj=proj
            self.grid.w,self.grid.h=4,1
            code="""
import json,sys
import numpy as np
from osgeo import gdal
root,grid=json.loads(sys.argv[1])
sys.path.insert(0,root)
import terrain_raster as tr,dom_model
gdal.UseExceptions()
for filename,kind,run in [('ortho','ortho','second'),('light','illumination','second'),('other','illumination','first')]:
    ds=tr.layer(filename+'.tif',grid,kind,run,gdal.GDT_UInt32,unit='radiance' if kind=='ortho' else None)
    if kind=='ortho':
        ds.SetMetadataItem('SOURCE_PRODUCT_ID','M013049982SE')
    tr.write(ds,0,0,np.array([[1,2,3,4]],dtype='u4'),np.ones((1,4),bool))
    ds=None
item=dict(source_run='second',product='M013049982SE',sensor='shadowcam',unit='radiance',
          files=dict(product='ortho.tif',illumination='light.tif'))
req=dict(grid=grid,options=dict(parent_id='first',sun_guided=True))
assert dom_model.Image(item,req).light((0,0,4,1)).tolist()==[[1,2,3,4]]
item['files']['illumination']='other.tif'
try:
    dom_model.Image(item,req)
except ValueError:
    pass
else:
    raise AssertionError('混用不同组的光照图')
"""
            run_gdal(work,PREFIX,code,json.dumps([str(Path(__file__).resolve().parents[1]/"planetary_workbench"),grid]))
            def registered(name,role):
                path=work/name
                return dict(name=name,role=role,attrs=attrs(path.stat()),sha256=digest(path))
            product=registered("ortho.tif","product")
            service=SimpleNamespace(store=SimpleNamespace(data_dir=base),environment=lambda:dict(selected_prefix=PREFIX))
            scene="M013049982S"
            records={scene:dict(meta=dict(local_path=str(work/"ortho.tif"),local_attrs=product["attrs"]))}
            def get(name):
                step=dict(kind="ortho",files=[product,registered(name,"illumination")],
                          result=dict(terrain_support=dict(solar=dict(method="solar_section_v1",positions=2))))
                (work/"step.json").write_text(json.dumps(step))
                evidence=Evidence(self.grid,1)
                local_lighting(service,evidence,records,[scene],lambda:None)
                return evidence.assess(Candidate((scene,),10),15)
            actual=get("light.tif")
            self.assertEqual((actual["light"],actual["preferred"]),(.5,.25))
            self.assertEqual(get("other.tif"),{})

    def propose(self,edges,available="AD",rim=1):
        rows={k:dict(id=k,footprint=box(i*1.5,1.5,i*1.5+2,2)) for i,k in enumerate("ABCD")}
        # A, B, C, D form a chain. D is pulled inside the same rim.
        rows["D"]["footprint"]=box(4.5,1.5,6,2)
        hits={k:dict(available=k in available) for k in rows}
        with patch.object(bridges,"projected",side_effect=lambda g,_:g),patch.object(bridges,"compact",side_effect=lambda r:r):
            return bridges.propose(self.grid,rows,["A","D"],hits,edges,rim,costs=dict(B=10,C=20))

    def test_route_budget_and_evidence(self):
        a=self.propose({})
        self.assertFalse(a["possibilities"])
        route=a["chains"][0]
        self.assertEqual((route["path"],route["unverified"],route["bytes"]), (list("ABCD"),3,30))
        self.assertFalse(route["confirmed"])
        self.assertEqual(a["measured"]["count"],2)
        self.assertFalse(self.propose({},rim=.4)["chains"])
        for limit,need in [(30,["B","C"]),(29,[])]:
            self.assertEqual(bridges.recommend(a,"AD",set(),set("AD"),dict(B=10,C=20),limit),need)
        b=self.propose({tuple(k):15 for k in ["AB","BC","CD"]},"ABCD",rim=0)
        self.assertTrue(b["chains"][0]["confirmed"])
        self.assertEqual(b["chains"][0]["downloads"],0)
        self.assertEqual(bridges.recommend(b,"AD",set(),set("ABCD"),{},0),["B","C"])

    def test_reinforcement_does_not_masquerade_as_another_component(self):
        # ABC is already a triangle. C is the only way to D. Z is isolated.
        chosen=list("ABCDZ")
        rows={k:dict(id=k) for k in "ABCDZXYW"}
        hits={k:dict(available=True) for k in rows}
        edges={tuple(sorted(k)):6 for k in ("AB","BC","AC","CD","AX","BX","AY","DY","DW","WZ")}
        with patch.object(bridges,"compact",return_value=None):
            plan=bridges.propose(self.grid,rows,chosen,hits,edges,0)
        entries={v["scene"]:v for v in plan["possibilities"]}
        self.assertNotIn("X",entries)
        self.assertEqual(entries["Y"]["components"],1)
        self.assertEqual(entries["Y"]["bypass"]["cuts"],["C"])
        self.assertEqual(entries["Y"]["bypass"]["edges"],[["C","D"]])
        self.assertTrue(entries["Y"]["confirmed"])
        self.assertEqual(entries["W"]["components"],2)
        self.assertEqual(bridges.recommend(plan,chosen,set(),set(rows),{},0),["W"])

    def test_automated_failure_with_fitted_manual_points_and_withheld_tracks(self):
        state=dict(id="r",versions=[dict(id="v",created_at="now",sha256="f"*64)],
                   inputs=[dict(id=k) for k in "ABC"])
        def pair(a,b,codes,**kwargs):
            return dict(left=a,right=b,matches=[[1,2,3,4,None,0,k,""] for k in codes],**kwargs)
        net=dict(stale=False,images=state["inputs"],filters={"min_pair":2},
                 points=[dict(id=k) for k in "1234"],
                 overrides={"3":dict(status="check"),"4":dict(status="inactive")},
                 pairs=[pair(0,1,"12",failed=True,manual_count=2),pair(1,2,"134")])
        ctl=SimpleNamespace(history=lambda tid:[state],detail=lambda *args:net)
        hits={k:dict(available=True,id=k) for k in "ABC"}
        measured,src=bridges.measured_edges(SimpleNamespace(control=ctl),"t",hits)
        self.assertEqual(measured,{("A","B"):2})
        self.assertEqual(src["counts"],[["A","B",2]])


if __name__=="__main__":
    unittest.main()
