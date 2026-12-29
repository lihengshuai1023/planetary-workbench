"""Two input jobs with the same local step name and one common terrain."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import dom_groups as groups, dom_fusion, production_derived as derived
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.delivery_plan import associated
from planetary_workbench.domain import ValidationError


def job(rid,sensor):
    binding=dict(id=rid)
    item=dict(id=rid,observation=rid,product_id="image"+rid,sensor=sensor,instrument=sensor,unit="radiance")
    r=dict(unit="radiance",surface="sphere",terrain_sha256="f"*64,camera_binding=binding,raster=dict(valid_pixels=4))
    merged=dict(id="merged",result=dict(elevation=True))
    dem=dict(id="d"*32,hash="a"*64,files=[dict(step="merged",role="product",sha256="f"*64)],
             reports={"merged":fingerprint(merged)})
    p=dict(region={},upstream=dem,grids=dict(output=dict(width=4,height=2,resolution_m=5)),
           steps=[dict(kind="ortho",id="ortho-1",index=0)],images=[item],camera_solution=dict(binding=binding),
           options=dict(mode=derived.ORTHO,surface="product"))
    return Path(rid),dict(id=rid,hash=rid*2,revision=3,completed=[dict(id="ortho-1",kind="ortho",result=r)]),p,{}


class Composite(TestCase):
    def setUp(self):
        self.a=job("1"*32,"nac")
        self.b=job("2"*32,"shadowcam")
        self.extra=self.b[0].name+":ortho-1"
        self.raw=dict(mode=derived.DISPLAY,parent_id=self.a[0].name,
            ortho_ids=["ortho-1",self.extra],ortho_runs=[dict(id=self.b[0].name,hash=self.b[1]["hash"])],
            rules=[dict(step=self.extra,action="lock",vertices=[[0,0],[1,0],[0,1]])])

    def prepare(self):
        opts=derived.options(self.raw)
        def registered(path,rec,role):
            return dict(id=rec["id"]+"/"+role,step=rec["id"],role=role,path=str(path))
        with patch.object(derived,"parent",return_value=self.b),patch.object(derived,"registered",registered):
            return dom_fusion.prepare(NS(store=NS(data_dir=Path())),dict(id="test",region={}),{},opts,*self.a)

    def test_retains_each_ortho_camera_and_window(self):
        self.b[2]["grids"]["output"]["tiling"]=dict(edge=512)
        p=self.prepare()
        self.assertIsNone(p["binding"])
        self.assertEqual([x["camera_id"] for x in p["scenes"]],[self.a[0].name,self.b[0].name])
        self.assertEqual(groups.origin(p,p["scenes"][1]),(p["additional_parents"][0],"ortho-1"))
        paths={"ortho-1/product":"first",self.b[0].name+"/ortho-1/product":"second"}
        request,script=dom_fusion.request(NS(plan=p),paths)
        self.assertEqual(script,"dom_render.py")
        self.assertEqual([x["files"]["product"] for x in request["scenes"]],["first","second"])
        self.assertEqual(request["scenes"][1]["step"],self.extra)
        with self.assertRaises(ValidationError):
            groups.origin(p,dict(p["scenes"][1],source_run=self.a[0].name))

    def test_peer_cohort_only_offers_finished_same_terrain_camera_strips(self):
        self.b[2]["grids"]["output"]["tiling"]=dict(edge=512)
        first,a=groups.cohort(self.a[2],self.a[1])
        other,b=groups.cohort(self.b[2],self.b[1])
        self.assertEqual(first,other)
        self.assertEqual(len(b-a),1)
        step=self.b[1]["completed"][0]["result"]
        for k,v in (("camera_binding",dict(id="wrong")),("terrain_sha256","x"),
                    ("raster",dict(valid_pixels=0)),("unit","iof")):
            old=step[k]
            with self.subTest(k=k):
                step[k]=v
                self.assertEqual(groups.cohort(self.b[2],self.b[1]),(first,set()))
            step[k]=old
        self.b[2]["grids"]["output"]["resolution_m"]=2
        self.assertNotEqual(groups.cohort(self.b[2],self.b[1])[0],first)

    def test_refuses_changed_lineage_and_duplicate_strip(self):
        for obj,k,v in [(self.b[1],"hash","stale"),(self.b[2]["grids"]["output"],"width",5),
                        (self.b[2]["upstream"],"id","e"*32),
                        (self.b[1]["completed"][0]["result"],"terrain_sha256","x"),
                        (self.b[1]["completed"][0]["result"],"camera_binding",dict(id="unknown"))]:
            old=obj[k]
            with self.subTest(key=k),self.assertRaises(ValidationError):
                obj[k]=v
                self.prepare()
            obj[k]=old
        self.b[2]["images"]=self.a[2]["images"]
        with self.assertRaisesRegex(ValidationError,"重复使用"):
            self.prepare()

    def test_refuses_undeclared_groups_and_paths(self):
        for change in [dict(ortho_runs=[]),dict(ortho_runs=self.raw["ortho_runs"]*2),
                       dict(ortho_ids=[self.extra]),dict(ortho_ids=["ortho-1","../ortho-1"])]:
            with self.assertRaises(ValidationError):
                derived.options(dict(self.raw,**change))

    def test_legacy_and_image_bounds_are_distinct_even_on_identical_grids(self):
        a,b=self.a[2],self.b[2]
        a["region"]=b["region"]=dict(west=12,east=13,north=44,south=43)
        self.assertEqual(groups.common(a),groups.common(b))
        a.update(output_scope="images",task_region=None)
        self.assertNotEqual(groups.common(a),groups.common(b))
        b.update(output_scope="images",task_region=dict(west=12.2,east=12.8))
        self.assertNotEqual(groups.common(a),groups.common(b))
        b["task_region"]=None
        self.assertEqual(groups.common(a),groups.common(b))
        broken=dict(b)
        del broken["task_region"]
        with self.assertRaisesRegex(ValidationError,"影像出图范围"):
            groups.common(broken)
        b["grids"]["output"]["partition_scope"]=dict(tile_ids=["R1C1"])
        with self.assertRaisesRegex(ValidationError,"分区冲突"):
            groups.common(b)

    def test_single_final_ortho_must_match_terrain_camera_and_valid_count(self):
        self.raw=dict(mode=derived.DISPLAY,parent_id=self.a[0].name,ortho_ids=["ortho-1"])
        result=self.a[1]["completed"][0]["result"]
        original=result.copy()
        for change in [dict(terrain_sha256="wrong"),dict(camera_binding=None),
                       dict(camera_binding=dict(id="changed")),dict(raster={}),
                       dict(raster=dict(valid_pixels=0)),dict(raster=dict(valid_pixels=-1)),
                       dict(raster=dict(valid_pixels=2,area_pixels=1))]:
            result.update(change)
            with self.subTest(change=change),self.assertRaises(ValidationError):
                self.prepare()
            result.update(original)
        result["raster"]["coverage_percent"]=0
        self.assertEqual(len(self.prepare()["scenes"]),1)

    def test_catalog_digest_covers_only_its_selected_ortho_report(self):
        snap=self.b[2]
        state=self.b[1]
        def digest():
            _,item=next(groups.candidates(snap,state,groups.common(snap),with_reports=True))
            return item["report"]
        self.assertEqual(digest(),self.prepare()["additional_parents"][0]["reports"]["ortho-1"])
        before=digest()
        state["completed"][0]["files"]=[dict(role="product",sha256="new")]
        self.assertNotEqual(digest(),before)

    def test_extra_camera_version_changed_before_local_rework(self):
        from planetary_workbench import production_rework
        base=self.prepare()
        base["options"]=derived.options(self.raw)
        updated=dict(base,ortho_bindings=[base["ortho_bindings"][0],dict(id="stale")])
        op=dict(action="lock",step=self.extra,window=[0,0,1,1])
        with patch.object(production_rework,"_source",return_value=(base,{},{})), \
             self.assertRaisesRegex(ValidationError,"相机"):
            production_rework.prepare(Path(),dict(id="test"),dict(base["options"],rework=op),updated)

    def test_missing_camera_solution_does_not_allow_grouping(self):
        self.b[2]["camera_solution"]=None
        with self.assertRaisesRegex(ValidationError,"相机版本"):
            self.prepare()

    def test_delivery_checks_shared_parent_twice_packages_once(self):
        snap=self.prepare()
        snap["options"]=self.raw
        top=NS(tid="test",rid="t",snap=snap)
        books={r.name:NS(rid=r.name,state=dict(state,status="succeeded"),invalid={},snap=s)
               for r,state,s,_ in (self.a,self.b)}
        merged=dict(id="merged",result=dict(elevation=True))
        books["d"*32]=NS(rid="d"*32,state=dict(hash="a"*64,status="succeeded",completed=[merged]),invalid={},
                         snap=dict(options=dict(mode="terrain_fusion")))
        views=NS(books=NS(get=lambda tid,rid:books[rid]))
        self.assertEqual(len(associated(views,top)),4)
        self.b[2]["upstream"]["reports"]["merged"]="stale"
        with self.assertRaisesRegex(ValidationError,"已变化"):
            associated(views,top)
