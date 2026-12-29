"""Offline delivery edge cases. Nothing starts production or reads an existing task."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from planetary_workbench import delivery_pdf, delivery_plan as plans, delivery_present as present
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.result_issues import PRIMARY
from test_delivery_pdf import Canvas
from test_production_rasters import PREFIX,AVAILABLE,run_gdal
from test_result_view import FIXTURE,SCIENCE


class ExportTests(unittest.TestCase):
    def test_qgis_product_switch_only_for_same_run_final_layers(self):
        from planetary_workbench.production_delivery import paired_products
        layers={"height":dict(run="A",id="dem/product"),
                "image":dict(run="A",id="mosaic/product"),
                "source":dict(run="B",id="dem/product"),
                "extra":dict(run="A",id="dem/interpolation")}
        for primary in ("dem/product","mosaic/product"):
            self.assertEqual(paired_products(layers,"A",primary),{"height":"DEM","image":"DOM"})
            self.assertEqual(paired_products(layers,"B",primary),{})
        self.assertEqual(paired_products(layers,"A","dem/interpolation"),{})
        self.assertEqual(paired_products({**layers,"copy":layers["image"]},"A","dem/product"),{})
        del layers["height"]
        self.assertEqual(paired_products(layers,"A","mosaic/product"),{})

    def test_single_parent_retry_same_hash_new_result(self):
        rec=dict(id="merged",result=dict(valid=4))
        parent=NS(rid="p",state=dict(hash="h",status="succeeded",completed=[rec]),invalid={},snap={})
        link=dict(id="p",hash="h",reports={"merged":fingerprint(rec)})
        root=NS(tid="t",rid="r",snap=dict(upstream=link))
        views=NS(books=NS(get=lambda *_:parent))
        self.assertEqual(plans.associated(views,root),[root,parent])
        rec["result"]["valid"]=3
        with self.assertRaisesRegex(ValidationError,"上游成果已变化"):
            plans.associated(views,root)

    def test_old_planar_record_without_version_matches_report(self):
        layer=dict(role="product",kind="ortho",type="image")
        root=NS(rid="r",version="v",state=dict(status="succeeded"),snap=dict(options=dict(mode="ortho")),
                layers={"one/product":layer},layer=lambda _:layer)
        headers=[dict(id=id_,evidence="external_samples") for id_ in ("old","new","broken")]
        def record(book,key,id_):
            if id_=="broken":raise ValidationError("missing record")
            return dict(id=id_,evidence="external_samples",basis={"sha256":"x"},source="fixture",
                        source_version="v1" if id_=="new" else None)
        with (patch.object(plans.planar_check,"history",return_value=headers),
              patch.object(plans.planar_check,"get",side_effect=record),
              patch.object(plans.result_review,"delivery_series",return_value={}),
              patch.object(plans,"capabilities",return_value={})):
            menu=plans.setup(None,root,"one/product")["planar"]
        self.assertEqual([v["evidence"] for v in menu],["dependent","external_samples"])

    def test_unmeasured_map_has_no_numeric_ramp_or_implied_pass(self):
        shape=dict(valid=0,area=81,width=9,height=9,range=[None,None],colors=None,
                   m_per_px=1,step=1,north_deg=None)
        grid=dict(name="Moon_South_Polar",resolution_m=1,width=9,height=9)
        step=dict(id="merged",kind="dem",results={})
        run=dict(id="r",revision=2,mode="terrain_fusion",grids=dict(output=grid),history=[step],
                 evaluation=[],plan_sha256="a"*64)
        doc=dict(map=shape,scope="area",primary=dict(step="merged",kind="dem",grid="output",title="DEM",unit="m"),
                 executions=[run],status=dict(run="succeeded",coverage=None,gap=None,evidence="not_evaluated"),
                 coverage=dict(complete_percent=91),limitations=[],issues=None,files=[],repeat_note="",
                 produced_at="2026-12-26T00:00:00+08:00")
        self.assertEqual(present.facts(doc)["cards"][0][1],"0%")
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            present.html_report(folder,doc)
            text=(folder/"report.html").read_text("utf-8")
            self.assertIn("研究区内没有有效值",text)
            self.assertNotIn('class="ramp"',text)
            canvas=Canvas()
            canvas.image=lambda *_:None
            page=delivery_pdf.Layout(folder,doc,canvas)
            page.start()
            page.figure()
            self.assertTrue(any("没有有效值" in text for _,text in canvas.pages[-1]))
        shape["area"]=0
        self.assertEqual(present.facts(doc)["cards"][0][1],"未记录")
        doc["scope"]="sampled"
        info=dict(valid=0,stats={"n":0})
        step["results"]["validation"]=dict(layers=[info],n_common=0)
        self.assertEqual(present.facts(doc)["cards"][2][1],"未检验")
        info.update(valid=1,stats={"n":1,"rmse":0.})
        self.assertEqual(present.facts(doc)["cards"][2][1],"0 m")

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 与月球投影依赖")
    def test_sparse_cog_empty_contours_and_distinct_sample_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            params=dict(science=str(SCIENCE),south=polar_projection("south")[:3],bits=PRIMARY)
            run_gdal(Path(tmp),PREFIX,FIXTURE+NATIVE,json.dumps(params))


NATIVE=r"""
from unittest.mock import MagicMock
from osgeo import ogr,gdal
import delivery_raster as dr,delivery_vectors as dv,result_diagnostics as rd
# Mock only the PyQGIS provider. The TIFF, COG, masks and GeoPackage are read by real GDAL.
for name in ("qgis","qgis.PyQt","qgis.PyQt.QtCore","qgis.PyQt.QtGui","qgis.core"):
    sys.modules[name]=MagicMock()
import delivery_qgis as dq
dq.QgsPointXY=lambda x,y:(x,y)
class Layer:
    def __init__(self,ok):
        self.ok=ok
        self.h,self.w=ok.shape
        self.queried=set()
        self.value=0.
    def width(self):return self.w
    def height(self):return self.h
    def bandCount(self):return 1
    def dataProvider(self):return self
    def sample(self,point,band):
        assert point not in self.queried
        self.queried.add(point)
        x,y=point
        if not self.ok[int(self.h-y),int(x)]:
            return float("nan"),False
        return self.value,True

ogr.UseExceptions()
for name,n,expected in (("empty",9,0),("zero",9,5),("sparse",9,1),("tiny",2,4),("single",1,1)):
    g=grid("south",[0,0,n,n])
    ok=np.full((n,n),name not in ("empty","sparse"),bool)
    if name=="sparse":
        ok[0,0]=True
    src=entry(g,name,np.zeros((n,n),"f4"),ok)
    src["layer"].update(kind="dem",range=[None,None])
    folder=Path(name)
    work=folder/"scratch"
    work.mkdir(parents=True)
    req=dict(work=dict(path=str(work),win=[0,0,n,n]),entry=src,context={},terrain=None,
             kernel=None,bits=doc["bits"],flags={},targets={})
    diagnostics=rd.diagnose(req)
    largest=dv.table(work,g,req["bits"],folder,{k:[k,k]for k in doc['bits']})
    info=dr.preview(src,folder,work,largest,doc["bits"])
    assert info["valid"]==int(ok.sum()) and info["area"]==n*n,info
    assert (info["range"]==[None,None])==(name=="empty"),info
    layers=dv.write(folder,work,dict(req,contour_m=1),diagnostics)
    assert layers==dict(aoi=1,gaps=int(not ok.all()),contours=0),layers
    copy=folder/"copy.tif"
    proof=dr.copy_map(src,copy,work,True)
    tags=gdal.Open(str(copy)).GetMetadata()
    assert tags["WORKBENCH_PRODUCT"]=="dem" and tags["WORKBENCH_ROLE"]=="product",tags
    assert tags["PIXEL_VALUES"]=="m",tags
    assert proof["values_checked"]==n*n and proof["samples"]==[None if name=="empty" else [0,0]],proof
    assert dq.sample(Layer(ok),copy,proof["samples"])==expected,name
    if name=="sparse":
        for mode in ("changed","shape"):
            layer=Layer(ok)
            if mode=="changed":layer.value=7.
            else:layer.w+=1
            try:dq.sample(layer,copy,proof["samples"])
            except ValueError:pass
            else:raise AssertionError(mode)
"""
