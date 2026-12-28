"""Map chips must reproduce the independent, original measurements of this edge."""
import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from planetary_workbench import joint_orthos as jo
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import digest
from planetary_workbench.production_grid import polar_projection
from test_production_rasters import AVAILABLE, PREFIX, run_gdal
from test_result_view import FIXTURE, SCIENCE


def proposal():
    return dict(scenes=[1,2], native=[[71,14.75,0,0],[47,3.125,0,0]], method="phase",
                a=[3,1],b=[9.5,3.625],xy=[[7,97],[20,91.75]])


def grid():
    return dict(extent=[0,-100,160,100],width=80,height=100,resolution_m=2.,proj="south")


class Observations(unittest.TestCase):
    def test_independent_centers_and_half_pixel(self):
        ev=proposal()
        center,which=jo.locations(ev,grid(),True,33)
        self.assertEqual(center,[[6,2]]*2)
        self.assertEqual(which,[[3,1],[10,4]])
        self.assertEqual(jo.locations(ev,grid(),False,33)[0],which)
        for bad in [dict(xy=[[6,98],[20,91.75]]),dict(b=ev["a"]),dict(a=[-1,2])]:
            with self.subTest(bad=bad),self.assertRaises(ValidationError):
                jo.locations(ev|bad,grid(),True,33)
        ev.update(b=[44,3.625],xy=[[7,97],[89,91.75]])
        with self.assertRaisesRegex(ValidationError,"增大窗口"):
            jo.locations(ev,grid(),True,33)
        self.assertEqual(jo.locations(ev,grid(),False,33)[0][1][0],44)

    def test_multiview_selects_only_unedited_direct_pair(self):
        ev=proposal()
        net=dict(schedule=dict(guided=dict(source="frozen")))
        track=dict(origin="frozen",evidence=dict(ev,scenes=[0,1]),edge_evidence=[ev])
        points={i:dict(source="guided",sample=v[0],line=v[1],initial=v[:2]) for i,v in zip(ev["scenes"],ev["native"])}
        def select(t=track,p=points):
            return jo.observation(net,t,[1,2],p)
        self.assertEqual(select(),ev)
        for change in (dict(origin="older"),dict(edge_evidence=[]),dict(edge_evidence=[ev,ev]),
                       dict(edge_evidence=[dict(ev,b=[float("nan"),4])]),dict(edge_evidence=[dict(ev,native=[])])):
            with self.subTest(change=change),self.assertRaises(ValidationError):
                select(track|change)
        for change in (dict(source="manual"),dict(line=3),dict(initial=[71,2])):
            with self.subTest(change=change),self.assertRaises(ValidationError):
                select(p=points|{1:points[1]|change})


class FrozenSource(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name).resolve()
        self.run=root/"network"
        self.run.mkdir()
        book=self.book=Mock()
        book.path=root/"ortho"
        book.invalid={}
        book.state=dict(id="ortho",hash="frozen",completed=[])
        book.snap=dict(images=[dict(sensor=s) for s in ("shadowcam","nac")],
                       region=dict(id="moon"),grids=dict(output=grid()),steps=[])
        def make(key,kind,index=None,needs=()):
            name=key+(".cub" if kind=="camera" else ".tif")
            path=book.path/"results"/key/name
            path.parent.mkdir(parents=True)
            path.write_bytes(key.encode())
            item=dict(name=name,attrs=attrs(path.stat()),sha256=digest(path),role="product")
            book.state["completed"].append(dict(id=key,files=[item]))
            book.snap["steps"].append(dict(id=key,index=index,dependencies=list(needs),kind=kind))
            return dict(path=str(path),step=key,sha256=item["sha256"],attrs=item["attrs"])
        self.terrain=make("ref","reference")
        camera=[make("cam"+str(i),"camera",i) for i in range(2)]
        orthos=[make("o"+str(i),"ortho",i,("cam"+str(i),"ref")) for i in range(2)]
        entries={o["step"]+"/product":dict(layer=dict(kind="ortho",grid="output",sha256=o["sha256"],
                     unit="iof" if i else "radiance",sensor=book.snap["images"][i]["sensor"]),**o)
                 for i,o in enumerate(orthos)}
        book.entry.side_effect=lambda k,**kwargs:entries[k]
        self.service=Mock()
        self.service.results.books.get.return_value=book
        self.reader=self.service.results.reader.run
        self.reader.return_value=[{},{}]
        self.net=dict(task_id="task",images=[{},*deepcopy(camera)],
                      schedule=dict(guided=dict(source="frozen",run="ortho",terrain=self.terrain["sha256"],
                                               ortho=[None,*(o["sha256"] for o in orthos)])))
        src=dict(run="ortho",run_sha256="frozen",grid=grid(),terrain=self.terrain,
                 camera=[{},*camera],ortho=[{},*orthos],previous=None,
                 sensors=[None,"shadowcam","nac"],region_sha256=fingerprint(book.snap["region"]))
        self.plan=dict(id=self.run.name,task_id="task",guided=src)
        self.state=dict(plan_sha256=fingerprint(self.plan))
        (self.run/"plan.json").write_text(json.dumps(self.plan))

    def read(self):
        return jo.windows(self.service,self.run,self.state,self.net,[1,2],proposal(),"ground",33)

    def test_read_rechecks_scene_order_and_preserves_distinct_points(self):
        data=self.read()
        self.assertEqual([f["index"] for f in data["frames"]],[1,2])
        self.assertEqual([f["unit"] for f in data["frames"]],["radiance","iof"])
        self.assertEqual(data["ground"]["xy"],proposal()["xy"])
        self.assertEqual([s["center"] for s in self.reader.call_args.args[1]["sources"]],[[6,2]]*2)
        self.assertEqual([s["pixel"] for s in self.reader.call_args.args[1]["sources"]],[[3,1],[10,4]])
        self.assertEqual(self.book.verify.call_count,2)

    def freeze(self):
        self.state["plan_sha256"]=fingerprint(self.plan)
        (self.run/"plan.json").write_text(json.dumps(self.plan))

    def test_old_plan_rebinds_sensors_from_the_verified_run_only(self):
        del self.plan["guided"]["sensors"]
        self.freeze()
        self.assertEqual([f["sensor"] for f in self.read()["frames"]],["shadowcam","nac"])
        self.assertNotIn("sensors",json.loads((self.run/"plan.json").read_text())["guided"])
        self.reader.reset_mock()
        self.book.state["hash"]="other"
        with self.assertRaises(ValidationError):
            self.read()
        self.reader.assert_not_called()
        self.book.state["hash"]="frozen"
        def mutate(*args):
            self.book.snap["images"][0]["sensor"]="nac"
            return [{},{}]
        self.reader.side_effect=mutate
        with self.assertRaises(ValidationError):
            self.read()

    def test_explicit_sensors_are_never_replaced(self):
        for sensors in (None,[],["shadowcam","nac"],[None,"nac","shadowcam"]):
            self.plan["guided"]["sensors"]=sensors
            self.freeze()
            with self.subTest(sensors=sensors), self.assertRaises(ValidationError):
                self.read()
        self.reader.assert_not_called()

    def test_reject_stale_run_grid_terrain_scene_and_version(self):
        for obj,key,wrong in ((self.state,"plan_sha256","other"),(self.book.state,"hash","new"),
                              (self.book.snap["grids"]["output"],"resolution_m",3.),
                              (self.net["images"][2],"sha256","unknown"),
                              (self.net["schedule"]["guided"],"terrain","older"),
                              (self.book.snap["steps"][-1],"dependencies",["cam0","ref"])):
            old=obj[key]
            obj[key]=wrong
            with self.subTest(key=key),self.assertRaises(ValidationError):
                self.read()
            obj[key]=old
        self.reader.assert_not_called()
        def mutate(*args):
            Path(self.terrain["path"]).write_text("terrain changed")
            return [{},{}]
        self.reader.side_effect=mutate
        with self.assertRaises(ValidationError):
            self.read()


RASTER=FIXTURE+r"""
import base64
g=grid("south",[200,200,280,280])
g["mask"]["coordinates"][0].append([[203,263],[208,263],[208,268],[203,268],[203,263]])
rows,cols=np.indices((80,80))
ok=np.ones_like(rows,dtype=bool)
ok[2,1]=False
sources=[dict(entry=entry(g,str(i),(rows*80+cols-12).astype("f4"),ok),pixel=p,center=[2,1])
         for i,p in enumerate(([0,0],[1,2]))]
r=rr.ground_pair(dict(sources=sources,side=33))
assert r[0]["raw"]==-12 and r[1]["raw"] is None
for i,p in enumerate(r):
    assert p["left"]==-14 and p["top"]==-15 and p["width"]==p["height"]==33
    path="/vsimem/check.png"
    gdal.FileFromMemBuffer(path,base64.b64decode(p["png"]))
    a=gdal.Open(path).ReadAsArray()
    gdal.Unlink(path)
    assert a.shape==(4,33,33) and p["valid_pixels"]==(a[3]>0).sum()
    assert not a[3,:,:14].any() and not a[3,:15].any() and a[3,15,14]==255
    assert not a[3,17,15] and not a[3,29,19]
sources[1].update(pixel=[5,14],center=[5,14])
p=rr.ground_pair(dict(sources=sources,side=33))[1]
assert p["raw"] is None and p["left"]==-11 and p["top"]==-2
sources[1]["entry"]=entry(g,"blank",rows.astype("f4"),~np.ones_like(ok))
p=rr.ground_pair(dict(sources=sources,side=33))[1]
assert not p["valid_pixels"] and p["stretch"]==[None,None]
print("done")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境")
class Raster(unittest.TestCase):
    def test_independent_raw_pixels_holes_and_transparent_edges(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as root:
            self.assertIn("done",run_gdal(Path(root),PREFIX,RASTER,json.dumps(doc)))
