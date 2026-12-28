"""Same-location original orthos must preserve masks, native values and provenance."""
from pathlib import Path
import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.result_sources import request, window
from test_production_rasters import AVAILABLE, PREFIX, run_gdal
from test_result_view import FIXTURE, SCIENCE


@unittest.skipUnless(shutil.which("node"), "需 Node 检验框选与最大连续备选矩形")
class SourceWindow(unittest.TestCase):
    def test_native_box_clipping_support_and_anchor(self):
        subprocess.run(["node", str(Path(__file__).with_name("result_source_window.cjs"))],
                       check=True, timeout=15)


class SourceAuthorization(unittest.TestCase):
    def setUp(self):
        self.view = Mock()
        grid = dict(width=30, height=20, resolution_m=3.)
        scenes = [dict(sensor=s, unit=u, step=str(i), product=str(i), id=i,
                       files={"product": str(i)+"/product"})
                  for i,(s,u) in enumerate((("nac","iof"),("shadowcam","radiance")),1)]
        self.display = Mock()
        self.display.layer.return_value = dict(step="display",kind="dom_fusion",role="source_review",grid="g")
        frozen = [dict(id=s["files"]["product"],sha256=s["step"]) for s in scenes]
        self.display.snap = dict(options=dict(source_review=True),scenes=scenes,
                                 upstream=dict(id="parent",hash="x",files=frozen))
        self.display.grids = {"g":grid}
        self.display.steps = {"display":dict(result=dict(display=dict(sources=scenes)))}
        self.display.entry.side_effect = lambda key,**kwargs: dict(layer=dict(id=key))
        self.layers = {s["files"]["product"]:dict(id=s["files"]["product"],grid="g",
                       kind="ortho",role="product",step=s["step"],sha256=s["step"],
                       sensor=s["sensor"],unit=s["unit"]) for s in scenes}
        self.parent = Mock()
        self.parent.state = {"hash":"x"}
        self.parent.grids = {"g":dict(grid)}
        self.parent.entry.side_effect = lambda key: dict(layer=self.layers[key])
        self.view.books.get.side_effect = lambda tid,rid,*args: {"run":self.display,"parent":self.parent}[rid]
        self.args = dict(layer="display/source_review",version="edition",primary=1,alternative=2,
                         row=10,column=18,radius=32)

    def test_second_run_can_reuse_local_step_number_but_not_the_first_raster(self):
        b=Mock(state={"hash":"y"},grids={"g":dict(self.parent.grids["g"],tiling=dict(edge=256))})
        second=self.display.snap["scenes"][1]
        second.update(source_run="extra",source_step="1",step="extra:1",files={"product":"extra/1/product"})
        self.display.snap["upstream"]["files"].pop()
        self.display.snap["additional_parents"]=[dict(id="extra",hash="y",files=[dict(id="1/product",sha256="2")])]
        layer=dict(self.layers["2/product"],id="1/product",step="1")
        b.entry.return_value=dict(layer=layer)
        self.view.books.get.side_effect=lambda tid,rid,*args:{"parent":self.parent,"extra":b,"run":self.display}[rid]
        request(self.view,"task","run",self.args)
        b.file.assert_called_once_with("1/product")
        self.parent.file.assert_called_once_with("1/product")
        b.entry.return_value=dict(layer=self.layers["1/product"])
        with self.assertRaisesRegex(ValidationError,"原正射"):
            request(self.view,"task","run",self.args)

    def test_scene_window_uses_registered_inputs_and_checks_full_polygon(self):
        self.display.layer.return_value["role"]="product"
        self.display.snap["options"]["mode"]="dom_fusion"
        self.display.layers={"display/"+role:{} for role in ("product","count","source","weights")}
        self.display.file.side_effect=lambda key:"registered/"+key
        self.parent.entry.side_effect=lambda key:dict(layer=self.layers[key],path="ortho/"+key)
        args=dict(layer="display/product",version="edition",window=[0,0,15,10],
                  vertices=[[0,0],[15,0],[0,10]])
        def run(**change):
            return window(self.view,"task","run",args|change)
        for bad in (dict(path="unknown"),dict(inputs=[]),dict(window=[0,0,15,8]),
                    dict(vertices=[[0,0],[15,10],[15,0],[0,10]]),
                    dict(window=[20,10,15,10],vertices=[[20,10],[35,10],[35,20]])):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                run(**bad)
        self.layers["2/product"]["sha256"]="changed"
        with self.assertRaises(ValidationError):
            run()
        self.view.analysis.run.assert_not_called()
        self.layers["2/product"]["sha256"]="2"
        run()
        payload=self.view.analysis.run.call_args.args[1]
        self.assertEqual(payload["vertices"],[[0.,0.],[.5,0.],[0.,.5]])
        self.assertEqual(payload["layers"]["weights"],"registered/display/weights")
        self.assertEqual([e["ortho"] for e in payload["inputs"]],["ortho/1/product","ortho/2/product"])
        self.assertEqual(self.parent.file.call_count,2)

    def test_reject_forged_fields_stale_parent_and_wrong_grid(self):
        def run(**change):
            return request(self.view,"task","run",self.args|change)
        for bad in (dict(path="image.tif"),dict(parent="other"),dict(primary=True),dict(alternative=3),
                    dict(primary=2),dict(column=30),dict(row=-1),dict(radius=80),dict(radius=129)):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                run(**bad)
        self.parent.state["hash"] = "other"
        with self.assertRaises(ValidationError):
            run()
        self.parent.state["hash"] = "x"
        for obj,key,wrong in ((self.layers["2/product"],"sha256","other"),
                              (self.layers["1/product"],"unit","radiance"),
                              (self.parent.grids["g"],"resolution_m",2.)):
            before = obj[key]
            obj[key] = wrong
            with self.assertRaises(ValidationError):
                run()
            obj[key] = before
        self.view.reader.run.assert_not_called()
        run()
        self.assertEqual(self.parent.file.call_count,2)
        self.assertEqual(self.display.file.call_count,3)


NATIVE=FIXTURE+r"""
import base64
g=grid("south",[200,200,280,280])
g["mask"]["coordinates"][0].append([[203,263],[208,263],[208,268],[203,268],[203,263]])
rrs,ccs=np.indices((80,80))
ok=np.ones_like(rrs,dtype=bool)
mask=ok.copy()
mask[1,2]=False
labels=np.ones_like(rrs,dtype="f4")
labels[4,4]=0
refs=[]
for i,sensor in enumerate(("nac","shadowcam"),1):
    values=np.full(ok.shape,-.015,"f4") if i==1 else (rrs*80+ccs).astype("f4")
    valid=mask.copy()
    if i==2:valid[3,4]=valid[4,4]=False
    e=entry(g,"raw"+str(i),values,valid)
    e["layer"].update(type="image",unit="iof" if i==1 else "radiance",sensor=sensor)
    l=entry(g,"who"+str(i),labels*i,ok)
    l["layer"]["type"]="category"
    refs.append(dict(entry=e,labels=l,index=i,product="M"+str(i)))
args=dict(entry=refs[0]["labels"],row=0,column=0,radius=32,sources=refs)
r=rr.source_pair(args)
assert r["side"]==65 and len(r["sources"])==2
support=np.frombuffer(base64.b64decode(r["support"]),dtype="u1").reshape((65,65))
assert not support[:32].any() and not support[:,:32].any()
assert support[32,32]==7 and support[46,37]==0   # both valid, and an inner hole
assert support[33,34]==4 and support[35,36]==5 and support[36,36]==1
assert ((support&6)==4).sum()==2  # old DOM valid but no value in the chosen alternate
assert abs(r["sources"][0]["value"]+.015)<1e-7 and r["sources"][1]["value"]==0
assert r["sources"][0]["stretch"][0]==r["sources"][0]["stretch"][1]
for source in r["sources"]:
    ds=None
    path="/vsimem/result.png"
    gdal.FileFromMemBuffer(path,base64.b64decode(source["png"]))
    ds=gdal.Open(path)
    a=ds.ReadAsArray()
    ds=None
    gdal.Unlink(path)
    assert a.shape==(4,65,65)
    alpha=a[3]
    assert not alpha[:32].any() and not alpha[:,:32].any()
    assert alpha[32,32]==255 and not alpha[33,34] and not alpha[46,37]
    assert (alpha>0).sum()==source["valid"]==33*33-1-25-(2 if source["index"]==2 else 0)
    assert np.array_equal((support&source["index"])!=0,alpha>0)
for bad in (dict(row=14,column=5),dict(row=1,column=2),dict(sources=[dict(refs[1],index=1)])):
    try: rr.source_pair(args|bad)
    except ValueError: pass
    else: raise AssertionError("accepted stale ID or invalid pixel")
print("done")
"""


@unittest.skipUnless(PREFIX and AVAILABLE, "需要 GDAL 科研环境与区域依赖")
class OrthoWindows(unittest.TestCase):
    def test_holes_boundaries_nonpositive_values_and_constant_image(self):
        doc = dict(science=str(SCIENCE), south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))
