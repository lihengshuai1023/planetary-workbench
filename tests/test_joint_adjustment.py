"""Cross-source controls, immutable camera versions and the boundaries of relative checks."""
import csv
import io
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planetary_workbench import control_import as ci, joint_model as model, joint_diagnostics as diag
from planetary_workbench import camera_native, joint_adjustment as joint, production_plan, terrain_gaps
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.nac_cdr import embedded
from test_production_cdr import synthetic_cdr


class OriginalImageTable(unittest.TestCase):
    header="point_id,file,sample_1based,line_1based,purpose\n"
    fit="AB,A,1,1,fit\nAB,B,10,20,fit\n"
    hold="H1,B,1,1,check\nH1,A,2,2,check\n"
    def setUp(self):
        self.images=[dict(name=n,path=n,product=n,id="id"+n,width=10,height=20,sha256=n.lower()*64) for n in "ABC"]

    def parse(self,text):
        return ci.parse(self.header+text,self.images[:2],"network")

    def test_identity_bounds_reference_and_split(self):
        meta,records=ci.parse(self.header+self.fit+self.hold+"AB,C,1.25,8,fit\n",self.images,"network")
        self.assertEqual(meta["tracks"],dict(fit=1,check=1))
        self.assertEqual(records["AB"]["links"],[[0,1],[0,2]])
        self.assertEqual(records["H1"]["reference"],1)
        self.assertEqual([m["initial"] for m in records["AB"]["measures"]],[[0.,0.],[9.,19.],[.25,7.]])
        self.assertEqual(self.parse(self.fit)[1]["AB"]["measures"][0]["measure_id"],
                         self.parse(self.fit.replace("A,1,1","A,3,4"))[1]["AB"]["measures"][0]["measure_id"])
        for text in [self.fit+"AB,A,3,4,fit\n",self.fit+self.hold.replace("2,2","1,1"),
                     self.fit.replace("10,20","11,20"),self.fit.replace("10,20","NaN,17"),
                     self.fit.replace("10,20","10,0"),self.fit.replace("10,20,fit","10,20,check")]:
            with self.assertRaises(ValidationError):self.parse(text)
        with self.assertRaises(ValidationError):
            ci.parse(self.header.replace("_1based","")+self.fit,self.images[:2])
        with self.assertRaises(ValidationError):
            ci.parse(self.header.strip()+",image_sha256\nAB,A,1,1,fit,"+"b"*64+"\nAB,B,2,3,fit,\n",self.images[:2],"network")

    def test_shared_observation_cannot_cross_split(self):
        text=self.fit+self.hold+"H2,A,2,2,check\nH2,B,4,6,check\n"
        self.assertEqual(self.parse(text)[0]["tracks"]["check"],2)
        with self.assertRaises(ValidationError):self.parse(text.replace("H2,A,2,2,check","H2,A,2,2,tune").replace("4,6,check","4,6,tune"))


class JointSolver(unittest.TestCase):
    def setUp(self):
        self.cameras=[dict(sensor=n) for n in ["nac","nac","shadowcam","shadowcam"]]
        self.tracks={str(i)+str(j):dict(purpose="fit",edges=[(i,i+1)],sl={i:(j,4.),i+1:(j+1.,9.)}) for i in range(3) for j in range(3)}
        self.tracks["check"]=dict(purpose="check",edges=[(0,3)],sl={0:(32.,32.),3:(17.,47.)})

    def test_joint_sensor_and_anchors(self):
        plan,skip=model.partition(self.tracks,self.cameras,model.options({"anchors":[1]},4))
        self.assertEqual((plan[0]["count"],plan[0]["anchor"],skip),(9,1,[]))
        pvl,mapping=model.pvl(plan[0],self.tracks,["A","B","C","D"])
        self.assertNotIn("check",mapping.values())
        self.assertEqual(pvl.count("Reference = True"),9)
        self.assertIn("Sample = 1.000000000000000",pvl)
        separate,skip=model.partition(self.tracks,self.cameras,model.options({"mode":"sensor","anchors":[1,3]},4))
        self.assertEqual([(g["anchor"],g["count"]) for g in separate],[(1,3),(3,3)])
        with self.assertRaises(ValidationError):model.partition(self.tracks,self.cameras,model.options({"anchors":[0,2]},4))
        disjoint={k:v for k,v in self.tracks.items() if not k.startswith("1")}
        with self.assertRaisesRegex(ValidationError,"桥接"):model.partition(disjoint,self.cameras,model.options({},4))
        for o in ({"anchors":[False]},{"surface_index":4},{"angles_sigma":math.nan},{"mode":"free"},{"reject":"no"},{"max_iterations":True}):
            with self.assertRaises(ValidationError):model.options(o,4)

    def test_shift_robustness_and_gauge(self):
        result=diag.translation([(0,1,(5.,1.))]*10+[(0,1,(-200.,1.)),(1,2,(1.,2.))],[0,1,2],0,1.)
        self.assertEqual(result["offsets"][0],(0.,0.))
        self.assertAlmostEqual(result["offsets"][2][0],5.9,places=5)
        self.assertAlmostEqual(result["offsets"][2][1],3.)
        with self.assertRaises(ValidationError):diag.translation([(1,2,(1.,2.))],[0,1,2],0,1.)

    def test_common_support(self):
        def source(n,omit=False,duplicate=False):
            table=io.StringIO()
            w=csv.writer(table)
            w.writerow(["purpose","sensor","point_id","scene_a","scene_b"]+[method+"_"+k+"_m" for method in diag.METHODS for k in ("dx","dy")])
            for i in range(3):
                w.writerow(["fit" if i==0 else "check","cross",str(i if not duplicate else 1),"A","B",0,0,1,1,2,0,
                            "" if omit and i==2 else i*n,0])
            return table.getvalue().encode()
        a=dict(task_id="a",version="b",network_sha256="x",run_id="r",id="1",surface={"sha256":"x"},diagnostics={"projection":"south"})
        b=dict(a,id="2")
        rows=diag.compare(a,b,[source(4),source(7,True)])
        self.assertEqual((rows[1]["common"],rows[1]["absent"],rows[1]["first"]["rmse"],rows[1]["second"]["rmse"]),(1,[0,1],4,7))
        for q in [a,dict(b,surface={"sha256":"other"}),dict(b,version="bad")]:
            with self.assertRaises(ValidationError):diag.compare(a,q,[])
        with self.assertRaises(ValidationError):diag.compare(a,b,[source(1),source(1,duplicate=True)])


class CameraBinding(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()

    def test_camera_and_terrain_versions(self):
        folder=self.root/"control"/"task"/("a"*32)/"solutions"/("b"*32)
        group=folder/"output/g0"
        group.mkdir(parents=True)
        f=group/"scene-0.cub"
        f.write_bytes(b"updated")
        c=dict(image_id="one",group=0,index=0,attrs=attrs(f.stat()),sha256=joint.digest(f))
        terrain=self.root/"moon.cub"
        terrain.write_bytes(b"terrain")
        s=dict(task_id="task",id=folder.name,version="c"*32,run_id=folder.parents[1].name,network_sha256="net")
        out=dict(s,cameras=[c,dict(c,image_id="two",group=1)],
                 surface=dict(path=str(terrain),attrs=attrs(terrain.stat()),sha256=joint.digest(terrain)))
        atomic_json(folder/"solution.json",out)
        atomic_json(folder/"state.json",dict(s,status="succeeded",solution_sha256=fingerprint(out)))
        ref=dict(run_id=s["run_id"],id=s["id"],version=s["version"],solution_sha256=fingerprint(out))
        case=dict(mode="dem",image_ids=["one","two"],camera_solution=ref,resolution_m=5)
        self.assertFalse(production_plan.options(case)["bundle"])
        for changes in [dict(bundle=True),dict(nac_spice=True),dict(camera_solution=dict(ref,id="bad"))]:
            with self.assertRaises(ValidationError):production_plan.options(dict(case,**changes))
        with (patch.object(joint,"_state",return_value={}),
              patch.object(joint,"_version",return_value=({"images":[]},"net")),
              patch.object(joint,"_stale",return_value=False)):
            def resolve(ids):
                return joint.frozen(self.root,"task",ref,ids,full=True)
            self.assertEqual(resolve(["one"])["updated"][0]["path"],str(f))
            for ids in [["one","two"],["unknown"],[]]:
                with self.assertRaises(ValidationError):resolve(ids)
            alias=self.root/"copy.cub"
            alias.hardlink_to(f)
            with self.assertRaises(ValidationError):camera_native.require_private(f)
            alias.unlink()
            terrain.write_bytes(b"changed terrain")
            with self.assertRaisesRegex(ValidationError,"形状面"):resolve(["one"])
            atomic_json(folder/"solution.json",dict(out,version="swapped"))
            with self.assertRaisesRegex(ValidationError,"指纹"):resolve(["one"])

    def test_embedded_cdr_requires_evidence(self):
        raw=synthetic_cdr(self.root).read_bytes()[:5064].rstrip()
        cube=self.root/"camera.cub"
        cube.write_bytes(b"header"+raw)
        label=[dict(path=["ORIGINALLABEL"],key=k,value=str(v)) for k,v in [("STARTBYTE",7),("BYTES",len(raw))]]
        record=dict(product_id="M117027072RC",samples=2532,lines=10,start="2010-01-01T23:16:45.646Z",stop="2010-01-01T23:16:45.652Z")
        scale=3.05185094759972e-05
        self.assertEqual(len(embedded(cube,label,record,scale,0)["md5"]),32)
        for r,s in [(dict(record,product_id="M117027072LC"),scale),(dict(record,lines=9),scale),(record,1.)]:
            with self.assertRaises(ValidationError):embedded(cube,label,r,s,0)
        cube.write_bytes(b"header"+raw[:-1])
        with self.assertRaises(ValidationError):embedded(cube,label,record,scale,0)

class TerrainCheck(unittest.TestCase):
    def polar(self,sign=-1):
        return dict(proj=f"+proj=stere +lat_0={90*sign} +k=1 +lon_0=0 +R=1737400 +units=m +no_defs",
                    extent=[-1000,-1000,1000,1000],resolution_m=8.,radius_m=1737400)

    def test_far_outside_oblique_rays_and_clearance(self):
        for sign in (-1,1):
            grid=self.polar(sign)
            ray=dict(origin=[0.,45000.,sign*1830000.],direction=[0.,0.,-sign],index=20)
            evidence=terrain_gaps.outside_output(ray,sign,grid)
            self.assertGreater(evidence["min_distance_m"],42000)
            self.assertEqual(evidence["index"],20)
            self.assertIsNone(terrain_gaps.outside_output(ray,sign,dict(grid,radius_m=1737100)))
            self.assertIsNone(terrain_gaps.outside_output(ray,sign,dict(grid,proj="+proj=eqc")))
            self.assertIsNone(terrain_gaps.outside_output(ray,sign,dict(grid,resolution_m=2000)))
            self.assertIsNone(terrain_gaps.outside_output(ray,sign,dict(grid,extent=[42000,-300,43800,300])))
            # Both endpoints of this ray miss the AOI. It passes through
            # the output at the nominal radius.
            ray["direction"]=[0.,-45000.,-sign*(1830000.-terrain_gaps.R)]
            self.assertIsNone(terrain_gaps.outside_output(ray,sign,grid))
            with self.assertRaises(ValueError):
                terrain_gaps.outside_output(dict(ray,direction=[0.,1.,0.]),sign,grid)

    def test_output_waiver_scoped_to_nominal_ortho(self):
        import json
        from types import SimpleNamespace
        from planetary_workbench.auditstate import atomic_json
        missing=dict(index=0,origin=[0.,45000.,-1830000.],direction=[0.,0.,1.])
        with TemporaryDirectory() as td,patch.object(terrain_gaps,"rays",return_value=[missing]):
            root=Path(td)
            def command(*_):
                payload=json.loads((root/"shape-check.json").read_text())
                proof=terrain_gaps.outside_output(missing,-1,payload.get("output"))
                atomic_json(root/"shape-result.json",dict(confirmed=bool(proof),outside=[proof] if proof else []))
            for mode,solution,n,ok in [("ortho",None,24,True),("ortho",{"id":"a"},24,False),
                                        ("ortho",None,3,False),("camera",None,24,False),("dem",None,24,False)]:
                ctx=SimpleNamespace(opts=dict(mode=mode),work=root,command=command,
                                    plan=dict(grids=dict(output=self.polar()),camera_solution=solution))
                report=dict(status="partial",measured=n,points=[dict(error="original")]+[{}]*n)
                self.assertEqual(terrain_gaps.verify(ctx,"test.cub","",report),ok)
                if ok:
                    self.assertEqual(report["outside_output"],1)
                    self.assertEqual(report["terrain_gaps"],0)
                    self.assertEqual(report["points"][0]["reason"],"outside_output")
                    self.assertEqual(report["points"][0]["error"],"original")
                else:
                    self.assertNotIn("scope",report)

    def test_near_side_polar_bounds(self):
        for sign in (-1,1):
            v=(60000.,-42000.,sign*1830000.)
            u=(0.,0.,-sign)
            boxes=list(terrain_gaps.boxes(v,u,sign))
            for k,(a,b,c,d) in enumerate(boxes):
                for frac in (0,.1,.5,1):
                    r=terrain_gaps.R-25000+50000*(k+frac)/len(boxes)
                    z=math.sqrt(r*r-v[0]**2-v[1]**2)
                    rho=2*terrain_gaps.R/(r+z)
                    x,y=v[1]*rho,-sign*v[0]*rho
                    self.assertTrue(a-.01<=x<=c+.01 and b-.01<=y<=d+.01)

    def test_only_ground_gap_errors_with_matching_rays(self):
        raw=("Group = GroundPoint\n Sample = 1.0\n Line = 2.0\n SpacecraftPosition = (0,0,-1900) <km>\n"
             " LookDirectionBodyFixed = (0,0,1)\n Error = no surface intersection\n End_Group\n")
        point=dict(sample=1.,line=2.,error="unprojectable")
        self.assertEqual(terrain_gaps.rays(raw,[point])[0]["origin"][2],-1900000.)
        for bad in [raw.replace("intersection","problem"),raw.replace("2.0","3.0"),raw.replace("<km>","")]:
            self.assertEqual(terrain_gaps.rays(bad,[point]),[])

    def test_cell_on_actual_ray_prevents_waiver(self):
        try:
            import numpy as np
            from osgeo import gdal,osr
        except ImportError:
            self.skipTest("需要 GDAL 与 NumPy")
        s=osr.SpatialReference()
        s.SetFromUserInput("+proj=stere +lat_0=-90 +lon_0=0 +k=1 +R=1737400 +units=m +type=crs")
        mem=gdal.GetDriverByName("MEM").Create("",256,256,1,gdal.GDT_Float32)
        mem.SetSpatialRef(s)
        v=(60000.,-42000.,-1830000.)
        z=math.sqrt(terrain_gaps.R**2-v[0]**2-v[1]**2)
        k=2*terrain_gaps.R/(terrain_gaps.R+z)
        mem.SetGeoTransform([v[1]*k-640,5,0,v[0]*k+640,0,-5])
        band=mem.GetRasterBand(1)
        band.Fill(-3.40282e38)
        request=dict(path="fake.cub",rays=[dict(origin=v,direction=(0.,0.,1.),index=1)])
        with patch.object(gdal,"OpenEx",return_value=mem),patch.object(gdal,"SetCacheMax"):
            self.assertTrue(terrain_gaps._missing(request))
            band.WriteArray(np.array([[1737400]],dtype="f4"),128,128)
            self.assertFalse(terrain_gaps._missing(request))
            outside=[]
            self.assertTrue(terrain_gaps._missing(dict(request,output=self.polar()),outside))
            self.assertEqual(outside[0]["index"],1)
            band.Fill(-2000.)
            self.assertFalse(terrain_gaps._missing(request))
            self.assertFalse(terrain_gaps._missing(dict(request,output=self.polar()),[]))
            mem.SetGeoTransform([0.,5,1,1000.,0.,-5])
            self.assertFalse(terrain_gaps._missing(request))

    def test_slanted_ray_over_edge_of_partial_terrain(self):
        try:
            import numpy as np
            from osgeo import gdal,osr
        except ImportError:
            self.skipTest("需要 GDAL 与 NumPy")
        s=osr.SpatialReference()
        s.SetFromUserInput("+proj=stere +lat_0=-90 +lon_0=0 +k=1 +R=1737400 +units=m +type=crs")
        ds=gdal.GetDriverByName("MEM").Create("",256,256,1,gdal.GDT_Float32)
        ds.SetSpatialRef(s)
        v=np.array([105000.,45000.,-1830000.])
        u=np.array([-.4,-.2,1.])
        u/=np.linalg.norm(u)
        def locate(height):
            r=terrain_gaps.R+height
            x,y,z=v+(-v@u-math.sqrt((v@u)**2+r*r-v@v))*u
            rho=2*terrain_gaps.R/(r-z)
            return y*rho,x*rho
        x,y=locate(1100.)
        ds.SetGeoTransform([x-642.5,5,0,y+642.5,0,-5])
        b=ds.GetRasterBand(1)
        b.Fill(-3.40282e38)
        b.WriteArray(np.array([[terrain_gaps.R]],dtype="f4"),128,128)
        req=dict(path="local.cub",rays=[dict(origin=v,direction=u)])
        with patch.object(gdal,"OpenEx",return_value=ds),patch.object(gdal,"SetCacheMax"):
            with patch.object(terrain_gaps,"MAX_SPLITS",0):
                self.assertFalse(terrain_gaps._missing(req))
            self.assertTrue(terrain_gaps._missing(req))
            # A supported spot at the actual radius still blocks the exception.
            px,py=locate(0.)
            b.WriteArray(np.array([[terrain_gaps.R]],dtype="f4"),128+round((px-x)/5),128-round((py-y)/5))
            self.assertFalse(terrain_gaps._missing(req))

