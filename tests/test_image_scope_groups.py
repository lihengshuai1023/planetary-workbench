"""Offline multi-run handoff. No task store, workers, camera tools or imagery."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import production_derived as derived
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import rectangle, ValidationError
from planetary_workbench.production_grid import make_grid


def area(size):
    return rectangle(dict(west=-size,east=size,south=-size,north=size))


def solution(root,tid,binding,ids,**kwargs):
    return dict(binding=binding,network_sha256="0"*64,surface=dict(kind="sphere"),
                updated=[dict(image_id=i) for i in ids])


class GroupedImageScope(TestCase):
    def test_without_drawn_region(self):
        self.pipeline(None)

    def test_saved_area_does_not_crop_products(self):
        self.pipeline(area(.001))

    def pipeline(self,active):
        region=area(.004)
        task=dict(id="t",name="demo",revision=4,region=active)
        scope=dict(region=region,output_scope="images",task_region=active)
        records={}
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        service=SimpleNamespace(store=SimpleNamespace(data_dir=root,get_task=lambda _:task))

        def register(key,snap,done):
            rid=key*32
            state=dict(id=rid,hash=fingerprint(snap),revision=4,completed=done)
            records[rid]=(root/rid,state,snap,{})
            return dict(id=rid,hash=state["hash"])

        def pair(key,ids):
            images=[dict(id=i,product_id=i,observation=i,instrument="NACL",sensor="nac",unit="iof",
                         size=128,lines=16,samples=8,level="calibrated",attached_camera=True,original={}) for i in ids]
            p=dict(id=key*16,number=1,indices=[0,1],sensor="nac",observations=list(ids))
            steps=[dict(id="s",kind="stereo"),dict(id="d",kind="dem",dependencies=["s"],pair=p)]
            stereo=dict(id="s",kind="stereo",result=dict(cloud=dict(area_pixels=64)),files=[])
            dem=dict(id="d",kind="dem",parents={"s":fingerprint(stereo)},
                     result=dict(unit="m",height_reference="sphere_1737400",raster=dict(valid_pixels=4)))
            snap=dict(**scope,task_id="t",steps=steps,images=images,camera_solution=solution(root,"t",dict(id=key),ids),
                      options=dict(mode="dem",pairs=[p],output_scope="images"),
                      grids=dict(output=make_grid(region,10,tile_size=128)))
            return register(key,snap,[stereo,dem])

        def asset(path,rec,role):
            return dict(id=rec["id"]+"/"+role,step=rec["id"],role=role,sha256="f"*64,size=8)

        def plan(mode,parent,**params):
            request=dict(mode=mode,parent_id=parent["id"],**params)
            checked=derived.plan(service,dict(selected_prefix="offline"),"t",request)
            snap=checked["snapshot"]
            self.assertEqual({k:snap[k] for k in scope},scope)
            self.assertEqual(task["region"],active)
            return snap

        with (patch.object(derived,"parent",side_effect=lambda root,tid,rid,*args:records[rid]),
              patch.object(derived,"check_source"),patch.object(derived,"registered",side_effect=asset),
              patch("planetary_workbench.joint_adjustment.frozen",side_effect=solution),
              patch("planetary_workbench.height_native.describe",return_value={}),
              patch("planetary_workbench.production_plan._environment",return_value={})):
            a,b=pair("a","AB"),pair("b","CD")
            terrain=plan(derived.TERRAIN,a,pair_ids=["a"*16],additional_runs=[dict(b,pair_ids=["b"*16])])
            self.assertEqual(len(terrain["camera_solution"]["components"]),2)
            merged=dict(id="merged",kind="dem",result=dict(unit="m",height_reference="sphere_1737400",
                        fusion=dict(stereo=dict(valid_pixels=8))))
            base=register("c",terrain,[merged])
            runs=[]
            for name,ids in (("d","AB"),("e","CD")):
                ortho=plan(derived.ORTHO,base,image_ids=list(ids),surface="stereo",resolution_m=5,follow_tiles=True)
                result=dict(unit="iof",surface="stereo",terrain_sha256="f"*64,raster=dict(valid_pixels=4),
                            camera_binding=ortho["camera_solution"]["binding"])
                runs.append(register(name,ortho,[dict(id=s["id"],kind="ortho",result=result)
                                                  for s in ortho["steps"] if s["kind"]=="ortho"]))
            opts=dict(ortho_ids=["ortho-1",runs[1]["id"]+":ortho-2"],ortho_runs=runs[1:])
            dom=plan(derived.DISPLAY,runs[0],**opts)
            self.assertEqual(dom["grids"]["output"],make_grid(region,5,tile_size=256))
            self.assertEqual([s["product"] for s in dom["scenes"]],["A","D"])
            task["region"]=area(.002)
            with self.assertRaisesRegex(ValidationError,"当前研究区"):
                plan(derived.DISPLAY,runs[0],**opts)
