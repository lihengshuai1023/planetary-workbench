"""Detector-derived search hints may not become native measurements by themselves."""
import csv
import io
import json
import math
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import control_craters as tables,crater_links as links,control_ground as ground
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from test_control_match import PREFIX


def csv_file(*rows,columns=tables.YOLO):
    buf=io.StringIO()
    writer=csv.writer(buf)
    writer.writerow(columns)
    writer.writerows(rows)
    return buf.getvalue()


class Binding(unittest.TestCase):
    grid=dict(width=256,height=190,resolution_m=2.,extent=[10,20,522,400])
    options=tables.options({},120)
    valid=["spot",94.5,44.5,32,8,.6,8]

    def parse(self,value):
        return tables.parse(value.encode("utf-8-sig"),self.grid,self.options,"camera.tif")

    def test_pixel_edges_confidence_and_unknown_risk(self):
        raw=csv_file(self.valid,["low",34,33,30,30,.4,15])
        rows,summary=self.parse(raw)
        self.assertEqual(summary["total"],2)
        self.assertEqual(summary["saturation_unknown"],2)
        self.assertEqual(summary["eligible"],1)
        self.assertEqual(rows,[dict(id="spot",xy=(94.5,44.5),diameter=16.,score=.6)])
        self.assertEqual(self.parse(csv_file())[1]["total"],0)
        for bad in ([""],["z",3,5,2,4,.7,1,""],self.valid[:-1],[*self.valid[:-1],0]):
            with self.assertRaises(ValidationError):
                self.parse(csv_file(bad))
        for column,value in ((0,""),(0,"b\nc"),(1,-.5),(2,190),(3,0),(4,"NaN"),(5,"inf"),(5,-1),(6,"nan")):
            row=self.valid.copy()
            row[column]=value
            with self.subTest(row=row),self.assertRaises(ValidationError):
                self.parse(csv_file(row))
        for text in (raw.replace("id,x","image_id,x"),csv_file(self.valid,self.valid),raw.replace(",w,",",diameter,")):
            with self.assertRaises(ValidationError):
                self.parse(text)

    def test_legacy_map_location_and_saturation(self):
        record=["A","a.tif",94.5,44.5,32,8,16,.6,199,311,"","edge"]
        def line(*rows):
            return csv_file(*rows,columns=tables.ARCHIVE)
        rows,info=self.parse(line(record))
        self.assertEqual(len(rows),1)
        self.assertEqual(info["source"],"a.tif")
        for i,v in ((1,"b.tif"),(8,200),(9,math.nan),(10,1.1),(6,4)):
            changed=record.copy()
            changed[i]=v
            changed[0]="B"
            with self.subTest(field=i),self.assertRaises(ValidationError):
                self.parse(line(record,changed))
        risk=record.copy()
        risk[0],risk[10]="C",.18
        options=tables.options(dict(max_saturation=.18),120)
        rows,info=tables.parse(line(record,risk).encode(),self.grid,options,"a")
        self.assertEqual([r["id"] for r in rows],["A"])
        self.assertEqual(info["saturation_unknown"],1)

    def test_manual_binding_uses_camera_id_and_version(self):
        photos=[dict(id=k) for k in ("m1","m2","m3")]
        views=[dict(sha256=str(i)*64,path=f"f{i}.tif") for i in range(3)]
        source=dict(ortho=views,grid=self.grid)
        raw=csv_file(*[[str(i),i*32,30+i**2,16,16,.7,8] for i in range(5)])
        a,b=[dict(text=raw,image_sha256=v["sha256"]) for v in views[::2]]
        def prepare(sel,confirmed=True):
            return tables.prepare(None,"task",dict(confirmed=confirmed,catalogues=sel),source,photos,96,False)
        stored,report=prepare(dict(m3=b,m1=a))
        self.assertEqual(set(stored["rows"]),{"0","2"})
        self.assertEqual([r["index"] for r in report["inputs"]],[0,2])
        with self.assertRaisesRegex(ValidationError,"确认"):
            prepare(dict(m1=a,m3=b),False)
        for sel in (dict(m1=b,m2=a),dict(m1=a),dict(m1=a,z=b),
                    dict(m1=dict(a,job="invalid"),m3=b),dict(m1=a,m3=dict(b,text=csv_file()))):
            with self.assertRaises(ValidationError):
                prepare(sel)
        with patch.object(tables,"_previous",return_value=(stored["rows"]["0"],{},{})):
            with self.assertRaisesRegex(ValidationError,"一景"):
                prepare(dict(m1=dict(a,original="old"),m3=dict(b,original="old")))

    def test_jobs_with_bad_history_do_not_hide_other_results(self):
        refs=[dict(id=k,path=k+".cub") for k in ("a","b")]+[dict(id=k,path=k+".tif") for k in ("oa","ob")]
        source=dict(run_sha256="v",ortho=[dict(path=k+".tif",step=k,sha256="a"*64) for k in ("oa","ob")])
        record=dict(id="oa",image_sha256="a"*64,count=9,csv="a.csv")
        good=dict(id="a"*32,name="yolo_crater",status="succeeded",created_at="now",detections=[record])
        other=dict(good,id="e"*32,detections=[dict(record,image_sha256="b"*64)])
        def history(task,*,include_logs,issues):
            self.assertFalse(include_logs)
            issues.append("一条无效记录")
            return [dict(good,id="b"*32,detections=[dict(id="ob",image_sha256="a"*64)]),
                    dict(good,id="c"*32,detections=None),
                    dict(good,id="d"*32,detections=[record,record]),other,good]
        service=SimpleNamespace(store=SimpleNamespace(get_task=lambda t:{}),
                                catalog=SimpleNamespace(references=lambda t:refs),
                                commands=SimpleNamespace(history=history))
        with patch.object(tables,"reference",side_effect=lambda r:r), patch.object(ground,"_source",return_value=source):
            result=tables.available(service,"t",dict(run="r",ids=["a","b"]))
        self.assertEqual([[job["id"] for job in item["jobs"]] for item in result["items"]],[["a"*32],[]])
        self.assertEqual(result["issues"][0],"一条无效记录")
        self.assertIn("3 批",result["issues"][1])

    def test_threshold_limits(self):
        for params in (dict(extra=1),dict(methods=[]),dict(methods=["vote"]*2),dict(gate=10),
                       dict(confidence=True),dict(cap=1.25),dict(cell=127),dict(min_side=90,max_side=60),
                       dict(signal="none"),dict(max_diameter=float("nan")),dict(allocation="top")):
            with self.subTest(params=params),self.assertRaises(ValidationError):
                tables.options(params,10)


COORDS=[(110,126),(192,105),(240,146),(238,262),(124,195),(126,256),(193,209),(264,188)]


def detections():
    left=[dict(id=f"a{i}",xy=[float(x),float(y)],diameter=28+i,score=.91-i*.02)
          for i,(x,y) in enumerate(COORDS)]
    right=[dict(p,id=f"b{i}",xy=[x+11+(i%3-1)*.2,y-6+(i%2)*.2])
           for i,(p,(x,y)) in enumerate(zip(left,COORDS))]
    return left,right


class Nominations(unittest.TestCase):
    def test_vote_graph_and_unique_ids_despite_distractor(self):
        left,right=detections()
        left[0]["transfer"]=dict(offset_px=[-92,1])
        right.append(dict(right[3],id="distractor",xy=[265,261]))
        opts=tables.options(dict(minimum=4,gate=2.),96)
        for method,result in links.match(left,right,opts).items():
            with self.subTest(method=method):
                self.assertEqual(result["status"],"nominated")
                self.assertLess(math.dist(result["offset_px"],[-11,6]),.21)
                self.assertEqual(len(result["pairs"]),8)
        pairs,summary=links.nominate(left,right,opts)
        self.assertEqual(len(pairs),len(left))
        self.assertTrue(all(r["ids"][0][1:]==r["ids"][1][1:] for r in pairs))
        self.assertTrue(all(len(r["methods"])==2 for r in pairs))
        self.assertEqual(next(p for p in pairs if p["ids"][0]=="a0")["transfer"],[left[0]["transfer"],None])
        self.assertEqual(summary["graph_nominated"],1)

    def test_duplicate_detection_has_no_id_or_order_tiebreak(self):
        left,right=detections()
        opts=tables.options(dict(minimum=4,gate=2.),96)
        duplicate=dict(right[1],id="another_detection")
        for others in ([duplicate,*right],[*right,duplicate]):
            proposed,stats=links.nominate(left,others,opts)
            self.assertEqual({p["ids"][0] for p in proposed},{r["id"] for r in left}-{"a1"})
            self.assertGreater(stats["ties"],0)
        # Equal precision across overlapping cells must not resolve by name.
        ties=links._tied([(("a","x"),1,.12),(("b","x"),1,.12),(("c","x"),1,.19)])
        self.assertEqual(ties,[set(),{"x"}])
        self.assertEqual(links._tied([(("a","x"),2,.12),(("b","x"),1,.12)]),[set(),set()])

    def test_incompatible_and_insufficient_are_not_edges(self):
        left,right=detections()
        opts=tables.options({},96)
        self.assertFalse(links.nominate(left,[dict(r,diameter=3) for r in right],opts)[0])
        self.assertFalse(links.nominate(left[:3],right,opts)[0])
        self.assertFalse(links.nominate(left,[],opts)[0])
        self.assertFalse(list(links._triangles([(1,1),(41,41),(81,81),(211,211)],opts)))

    def test_balanced_rounds_budget_and_determinism(self):
        left,_=detections()
        distant=dict(left[0],xy=(1300,1200),score=.5,id="sparse")
        opts=tables.options(dict(cap=2),96)
        selected=links.choose(left+[distant],opts)
        self.assertEqual([p["id"] for p in selected],["a0","sparse","a1","a2"])
        limited=links.choose(left+[distant],dict(opts,allocation="cap"))
        self.assertEqual([p["id"] for p in limited],["a0","a1","sparse"])

@unittest.skipUnless(PREFIX,"需要 GDAL、OpenCV 与 NumPy")
class ImageEvidence(unittest.TestCase):
    def run_optics(self,script):
        settings=dict(ground=ground.options(dict(stride=0,methods=[],minimum=3,spacing=12)),
                      tables=tables.options({},96),algorithm=tables.digest(tables.LINKER),coordinates=detections())
        setup="""
import runpy,sys,numpy as np,cv2 as cv,json,math
from osgeo import gdal,osr
gdal.UseExceptions()
osr.UseExceptions()
cv.setNumThreads(1)
lib,tx=map(runpy.run_path,sys.argv[1:3])
s=json.loads(sys.argv[3])
opts=s["ground"]
rng=np.random.default_rng(47)
src=cv.GaussianBlur(rng.normal(size=(384,384)).astype("float32"),(0,0),2.)
def warped(img,x,y):
    return cv.warpAffine(img,np.float32([[1,0,x],[0,1,y]]),img.shape[::-1],flags=cv.INTER_CUBIC)
def save(name,data,x0=0,y0=0,res=2,k=0,body=1737400):
    ds=gdal.GetDriverByName("GTiff").Create(name,data.shape[1],data.shape[0],1,gdal.GDT_Float32)
    ref=osr.SpatialReference()
    ref.SetFromUserInput(f"+proj=stere +lat_0=-90 +lon_0={k} +R={body} +units=m +type=crs")
    ds.SetSpatialRef(ref)
    ds.SetGeoTransform([x0,res,0,y0,0,-res])
    ds.GetRasterBand(1).SetNoDataValue(-9999.)
    ds.GetRasterBand(1).WriteArray(data)
    ds.FlushCache()
    return ds
"""
        with tempfile.TemporaryDirectory() as tmp:
            env=child_environment(PREFIX)
            env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
            proc=subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",setup+script,
                    str(ground.WORKER),str(tables.TRANSFER),json.dumps(settings)],
                    cwd=tmp,env=env,timeout=90,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            self.assertEqual(proc.returncode,0,proc.stdout[-1300:])

    def test_different_illumination_known_derivatives_not_bbox_or_noise(self):
        self.run_optics("""
from collections import Counter
left,right=s["coordinates"]
spec=dict(tables=[left,right],algorithm=s["algorithm"],settings=s["tables"])
proposals,info=lib["crater_hints"](spec,opts)
assert len(proposals)==8
gx=cv.Sobel(src,cv.CV_32F,1,0)
gy=cv.Sobel(src,cv.CV_32F,0,1)
dx,dy=12.4,-4.85
a=save("a.tif",gx)
b=save("b.tif",warped(gy,dx,dy))
counter=Counter()
def test(b,records):
    return list(lib["candidates"](a,b,opts,[],counter,Counter(),records))
rows=test(b,proposals)
assert len(rows)>=6,(len(rows),counter)
for r in rows:
    assert r["method"]=="landmark"
    err=math.dist(np.subtract(r["b"],r["a"]),(dx,dy))
    assert err<.35,err
    assert math.dist(r["a"],np.subtract(r["crater"]["a"],.5))>.01
    assert r["roundtrip"]<.45
assert not test(save("blank.tif",np.zeros_like(src)),proposals)
assert not test(save("other.tif",rng.normal(size=src.shape).astype("float32")),proposals)
assert not test(b,[dict(p,signal="agree") for p in proposals])
same=save("same.tif",warped(gx,dx,dy))
assert len(test(same,[dict(p,signal="agree") for p in proposals]))>=6
border=[dict(p,a=[2.,3.],b=[16.,2.]) for p in proposals]
assert not test(same,border)
split=dict(opts,stride=4,holdout="tune")
f1=lib["crater_hints"](spec,split)[0]
more=[[dict(p,id="alt"+p["id"],xy=[p["xy"][0]+520,p["xy"][1]]) for p in t] for t in spec["tables"]]
f2=lib["crater_hints"](dict(spec,tables=[p+q for p,q in zip(spec["tables"],more)]),split)[0]
assert [r for r in f2 if r["purpose"]=="tune"]==f1 and len(f2)>len(f1)
assert all(p["purpose"]=="tune" for p in f1)
""")

    def test_rebase_crop_subpixel_translation_rejects_unsupported_content(self):
        self.run_optics("""
src[125:135,91:130]=-9999.
old=save("old.tif",src)
dx,dy=21.37,-12.63
new=save("new.tif",warped(src,dx-18,dy-11),36,-22)
meta=tx["geometry"](old,new)
assert meta["offset_px"]==[-18,-11],meta
points=s["coordinates"][0]+[dict(xy=[-2000,30])]
def check(other):
    return tx["transfer"](old,other,points,40,meta)
out=check(new)
report=out["report"]
assert report["kept"]>=5 and report["rejected"]["outside"]==1 and report["rejected"]["no_support"]>0,report
for r in out["rows"]:
    m=r["transfer"]
    assert math.dist(m["offset_px"],[dx,dy])<.25,m
    assert math.dist(np.subtract(r["xy"],m["original"]),[dx-18,dy-11])<.25
assert not check(save("noise.tif",rng.normal(size=src.shape).astype("float32")))["rows"]
assert not check(save("flat.tif",np.zeros_like(src)))["rows"]
for i,fields in enumerate((dict(k=90),dict(body=6371000),dict(res=1))):
    try:
        tx["geometry"](old,save(f"wrong{i}.tif",src,**fields))
    except ValueError:
        continue
    raise AssertionError(fields)
repeat=np.tile(rng.normal(size=(16,16)).astype("float32"),(24,24))
old=save("repeat.tif",repeat)
out=check(old)
assert not out["rows"] and out["report"]["rejected"]["ambiguous"]>0,out
""")
