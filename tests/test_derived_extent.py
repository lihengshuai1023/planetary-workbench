"""Small synthetic plans. No workers, image files or network requests."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import (compute_chain, production, production_derived as derived, production_targets,
                                 result_report, terrain_groups, workflow_product)
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ConflictError, rectangle, ValidationError
from planetary_workbench.production_grid import make_grid
from test_result_assessment import book, inspect


def area(d):
    return rectangle(dict(west=-d,east=d,south=-d,north=d))


class DerivedExtent(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.task=dict(id="t",name="demo",revision=3,region=area(.001))
        store=SimpleNamespace(data_dir=Path(root.name),get_task=lambda _:self.task)
        self.service=SimpleNamespace(store=store)
        self.scope=dict(output_scope="images",region=area(.004),task_region=self.task["region"])

    def test_original_boundary_guard_and_legacy(self):
        scope=self.scope
        self.assertTrue(derived.matches_region(scope,self.task))
        self.assertTrue(derived.matches_region(dict(region=scope["task_region"]),self.task))
        self.assertFalse(derived.matches_region(dict(region=scope["region"]),self.task))
        self.assertFalse(derived.same_extent(scope,dict(region=scope["region"])))
        self.assertFalse(derived.same_extent(scope,dict(scope,task_region=None)))
        self.assertFalse(derived.matches_region(scope,dict(region=scope["region"])))
        self.assertFalse(derived.matches_region(dict(output_scope="images",region=area(.002)),dict(region=None)))
        self.assertTrue(derived.matches_region(dict(scope,task_region=None),dict(region=None)))

    def test_three_images_two_pairs_to_terrain_ortho_and_display(self):
        self._check_image_chain()

    def test_image_chain_without_task_area(self):
        self.task["region"]=self.scope["task_region"]=None
        self._check_image_chain()

    def _check_image_chain(self):
        ims=[dict(id=k,product_id=k,unit="iof",level="calibrated",attached_camera=True,
                  size=512,samples=8,lines=16,observation=k,sensor="nac") for k in "ABC"]
        output=make_grid(self.scope["region"],10)
        steps,done,pairs=[],[],[]
        for n in range(2):
            p=dict(id=str(n)*16,number=n+1,indices=[n,n+1],observations=list("ABC"[n:n+2]),sensor="nac")
            s,d="s"+str(n),"d"+str(n)
            steps.extend([dict(id=s,kind="stereo"),dict(id=d,kind="dem",dependencies=[s],pair=p)])
            stereo=dict(id=s,kind="stereo",result=dict(cloud=dict(area_pixels=64)),files=[])
            done.extend([stereo,dict(id=d,kind="dem",parents={s:fingerprint(stereo)},
                                     result=dict(height_reference="sphere_1737400",unit="m"))])
            pairs.append(p)
        source=dict(**self.scope,revision=3,camera_solution=dict(binding={"id":"c"}),
                    options=dict(mode="dem",pairs=pairs,output_scope="images"),
                    grids=dict(output=output),steps=steps,images=ims)
        def plan(snap,records,mode,**params):
            rid="a"*32
            parent=(Path(rid),dict(id=rid,hash=fingerprint(snap),revision=3,completed=records),snap,{})
            opts=dict(mode=mode,parent_id=rid,**params)
            def cameras(root,src,indices,**kw):
                return [src["images"][i] for i in indices],dict(binding={"id":"c"})
            def asset(path,rec,role):
                return dict(id=rec["id"]+"/"+role,size=8,step=rec["id"],role=role,sha256="f"*64)
            with (patch.object(derived,"parent",return_value=parent),
                  patch.object(derived,"select_images",side_effect=cameras),
                  patch.object(derived,"registered",side_effect=asset),
                  patch("planetary_workbench.height_native.describe",return_value={}),
                  patch("planetary_workbench.production_plan._environment",return_value={})):
                checked=derived.plan(self.service,dict(selected_prefix="offline"),"t",opts)
                self.assertEqual(checked["hash"],fingerprint(checked["snapshot"]))
                child=checked["snapshot"]
                def verify(**fields):
                    compute_chain._verify_child(snap,parent[1],opts,dict(child,**fields))
                verify()
                with self.assertRaisesRegex(ConflictError,"成果记录"):
                    verify(upstream=dict(child["upstream"],reports={}))
                with self.assertRaisesRegex(ConflictError,"出图范围"):
                    verify(region=self.task["region"])
                with self.assertRaisesRegex(ConflictError,"选定分区"):
                    verify(grids=dict(output=dict(child["grids"]["output"],partition_scope={"tile_ids":["R1C1"]})))
                with self.assertRaisesRegex(ValidationError,"相机改正"):
                    verify(binding={"id":"other-camera"})
                field={derived.TERRAIN:"groups",derived.ORTHO:"images",derived.DISPLAY:"scenes"}[mode]
                with self.assertRaisesRegex(ConflictError,"成果记录"):
                    verify(**{field:child[field][::-1]})
                return child
        terrain=plan(source,done,derived.TERRAIN,pair_ids=[p["id"] for p in pairs])
        self.assertEqual(len(terrain["groups"]),2)
        self.assertEqual(len(terrain["images"]),3)
        merged=dict(id="merged",kind="dem",result=dict(height_reference="sphere_1737400",unit="m",
                    fusion=dict(stereo=dict(valid_pixels=4))))
        ortho=plan(terrain,[merged],derived.ORTHO,image_ids=list("ABC"),surface="stereo",resolution_m=5)
        projected=[dict(id=s["id"],kind="ortho",result=dict(unit="iof",surface="stereo",
                        camera_binding={"id":"c"},terrain_sha256="f"*64,raster=dict(valid_pixels=4)))
                   for s in ortho["steps"] if s["kind"]=="ortho"]
        display=plan(ortho,projected,derived.DISPLAY,ortho_ids=[p["id"] for p in projected])
        for snap in (terrain,ortho,display):
            self.assertTrue(derived.same_extent(source,snap))
            self.assertIn("影像出图范围",snap["warnings"][0])
            self.assertEqual("原任务研究区" in snap["warnings"][0],bool(self.task["region"]))
            self.assertNotIn("output_scope",snap["options"])
        self.assertEqual(display["grids"]["output"],make_grid(self.scope["region"],5))
        self.assertEqual(self.task["region"],self.scope["task_region"])
        self.task["region"]=area(.002)
        with self.assertRaisesRegex(ValidationError,"当前研究区"):
            plan(source,done,derived.TERRAIN,pair_ids=[pairs[0]["id"]])

    def test_group_catalog_rejects_other_scope_and_other_image_union(self):
        root=self.service.store.data_dir/"production"/"t"
        self.service.production=SimpleNamespace(_run=lambda tid,rid:root/rid,_task_folder=lambda tid:root)
        base=dict(options=dict(mode="dem",pairs=[{}]),camera_solution={"version":1})
        snaps={"a":dict(base,**self.scope),"b":dict(base,**self.scope),
               "c":dict(base,**self.scope)|dict(region=area(.003)),"d":dict(base,region=self.task["region"])}
        for key in snaps:
            (root/(key*32)).mkdir(parents=True)
        with (patch.object(production,"document",side_effect=lambda p:p.parent.name[0]),
              patch.object(production,"snapshot_for",side_effect=lambda p,k:snaps[k]),
              patch.object(terrain_groups,"overview",side_effect=lambda snap,k,details:dict(id=k,created=k))):
            self.assertEqual([v["id"] for v in terrain_groups.catalog(self.service,"t")],["d"])
            self.assertEqual([v["id"] for v in terrain_groups.catalog(self.service,"t","a"*32)],["b","a"])
            self.task["region"]=None
            with self.assertRaises(ValidationError):
                terrain_groups.catalog(self.service,"t","a"*32)

    def test_report_targets_and_adoption_identify_image_coverage(self):
        b=book(kind="mosaic",mode="mosaic",valid=100)
        b.snap.update(self.scope,revision=3,targets=dict(version=1,settings=production_targets.presets()["standard"]["values"]))
        b.snap["options"]["output_scope"]="images"
        b.snap["extent_evidence"]=dict(kind="image_union",sources=["/private/input.tif"])
        b.grids["output"]["wkt"]="Moon"
        b.state.update(revision=3)
        b.steps["final"]["files"]=[dict(role="product",name="out.tif",size=100,sha256="b"*64)]
        self.assertEqual(inspect(b)["output_scope"],"images")
        self.assertEqual(production_targets.check(b.snap,b.state["completed"])["output_scope"],"images")
        doc=result_report.make([b],"final/product",dict(format="none",gpkg=False,qgis=False,pdf=False,
            diagnose=False,contour_m=None),[],dict(diagnostic=None,map={}),[])
        self.assertEqual(doc["coverage"]["output_scope"],"images")
        self.assertIn("原任务研究区",doc["limitations"][0])
        self.assertNotIn("/private",str(doc))
        audit=doc["executions"][0]
        self.assertEqual(audit["task_region_sha256"],fingerprint(self.task["region"]))
        self.assertEqual(audit["region_sha256"],fingerprint(self.scope["region"]))
        jobs=SimpleNamespace(_run=lambda tid,rid:Path(rid))
        with (patch.object(production,"document",return_value=b.state),
              patch.object(production,"snapshot_for",return_value=b.snap),
              patch.object(production,"invalid_steps",return_value={})):
            product=workflow_product._product(jobs,self.task,b.snap["targets"],"a"*32)
            self.assertIn("影像范围",product["title"])
            with self.assertRaises(ValidationError):
                workflow_product._product(jobs,dict(self.task,region=area(.002)),b.snap["targets"],"a"*32)
