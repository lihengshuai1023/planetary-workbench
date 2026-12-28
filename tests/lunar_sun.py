"""Read-only comparison of two real final ortho runs, with and without solar checks."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
import csv
import json
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal
sys.path.insert(0,str(Path(__file__).resolve().parent))
import lunar_rework_compare as replay
import lunar_dom_compare as display
import production_raster as geo
import terrain_raster as tr


def reference_layers(base,lit):
    link=display.doc(base/(lit+".json"))
    home=base/"app/production"/link["task"]

    def rasters(run):
        frozen=display.doc(run/"snapshot.json")
        state=display.doc(run/"state.json")
        assert state["status"]=="succeeded"
        layers={}
        for item in state["completed"]:
            if item["kind"] not in ("reference","ortho"):
                continue
            for f in item["files"]:
                p=display.checked(run/"results"/item["id"]/f["name"],f["sha256"])
                if p.suffix==".tif":
                    layers[item["id"]+"/"+f["role"]]=str(p)
        terrain=gdal.Open(layers.pop("reference/product"))
        return frozen,layers,terrain

    old,before,a=rasters(home/link["baseline"])
    frozen,after,b=rasters(home/link["id"])
    for k in ("region","images","reference","camera_solution"):
        assert old.get(k)==frozen.get(k),k
    assert frozen["options"].get("sun_m") or frozen["options"].get("trace_m")
    assert not old["options"].get("sun_m") and not old["options"].get("trace_m")
    assert all(frozen["options"][k]==v for k,v in old["options"].items() if k not in ("trace_m","sun_m"))
    grid=frozen["grids"]["output"]
    assert dict(old["grids"]["output"],reference_padding=grid["reference_padding"])==grid
    offset=grid["reference_padding"]-old["grids"]["output"].get("reference_padding",4)
    assert offset>=0 and (a.RasterXSize+2*offset,a.RasterYSize+2*offset)==(b.RasterXSize,b.RasterYSize)
    assert a.GetSpatialRef().IsSame(b.GetSpatialRef())
    assert np.allclose(gdal.ApplyGeoTransform(b.GetGeoTransform(),offset,offset),
                       gdal.ApplyGeoTransform(a.GetGeoTransform(),0,0),atol=1.e-6,rtol=0)
    assert a.GetGeoTransform()[1:3]+a.GetGeoTransform()[4:]==b.GetGeoTransform()[1:3]+b.GetGeoTransform()[4:]
    for y in range(0,a.RasterYSize,256):
        shape=a.RasterXSize,min(256,a.RasterYSize-y)
        for left,right in zip((a,a.GetRasterBand(1).GetMaskBand()),(b,b.GetRasterBand(1).GetMaskBand())):
            np.testing.assert_array_equal(left.ReadAsArray(0,y,*shape),right.ReadAsArray(offset,y+offset,*shape))
    print("equal reference terrain",a.RasterXSize*a.RasterYSize,"extra margin",offset)
    return frozen,before,after


def audit(base,control,lit):
    if control=="reference":
        frozen,before,all_layers=reference_layers(base,lit)
    else:
        frozen,before,all_layers=stereo_layers(base,control,lit)
    grid=frozen["grids"]["output"]
    replay.compare(before,{k:all_layers[k] for k in before},grid)
    solar_checks(frozen,all_layers,grid)


def stereo_layers(base,control,lit):
    old,before=replay.read(base,control)
    frozen,all_layers=replay.read(base,lit)
    for k in ("grids","images","camera_solution","upstream"):
        assert old[k]==frozen[k],k
    assert frozen["options"]["sun_m"]>0 and not old["options"].get("sun_m")
    for k in old["options"]:
        if k!="sun_m":
            assert old["options"][k]==frozen["options"][k],k
    return frozen,before,all_layers


def solar_checks(frozen,all_layers,grid):
    steps=[step for step in frozen["steps"] if step["kind"]=="ortho"]
    assert steps and (frozen["options"].get("sun_m") or frozen["options"].get("trace_m"))
    for step in steps:
        key=step["id"]+"/"
        directory=Path(all_layers[key+"product"]).parent
        report=json.loads((directory/"step.json").read_text())
        support=report["result"]["terrain_support"]
        solar=support.get("solar")
        traced=bool(frozen["options"].get("trace_m"))
        assert traced==bool(support.get("trace"))==(key+"visibility" in all_layers)
        assert bool(frozen["options"].get("sun_m"))==bool(solar)
        if support.get("terrain_source")=="reference" and not frozen.get("camera_solution"):
            assert not report["result"].get("camera_binding")
        for f in report["files"]:
            display.checked(directory/f["name"],f["sha256"])
        if support.get("trace"):
            trace=support["trace"]
            product=tr.aligned(all_layers[key+"product"],grid)
            sight=tr.aligned(all_layers[key+"visibility"],grid)
            terrain=tr.aligned(all_layers[key+"support"],grid)
            counts=Counter()
            for win,_,_ in tr.tiles(grid,edge=331):
                (_,valid),(v,inside),(risks,recorded)=[geo.pixels(q,win) for q in (product,sight,terrain)]
                assert not (valid&~inside).any()
                np.testing.assert_array_equal(inside,recorded)
                np.testing.assert_array_equal(inside&(v==2),inside&(risks&512!=0))
                np.testing.assert_array_equal(inside&(v==3),inside&(risks&1024!=0))
                counts.update(dict(zip(*np.unique(v[valid],return_counts=True))))
            assert counts[1]==support["clear"] and counts[2]==trace["blocked"]
            assert sum(counts.values())-counts[1]-counts[2]==trace["unknown"]
            assert sum(counts.values())==support["available"]
            print(step["id"],"visibility", {int(k):int(v) for k,v in counts.items()})
        if not solar:
            assert not frozen["options"].get("sun_m")
            assert not any(key+k in all_layers for k in ("sun_margin","illumination"))
            continue
        with (directory/"sun-samples.csv").open(newline="") as f:
            knots=list(csv.DictReader(f))
        assert len(knots)==solar["positions"] and solar["checked"]>=2
        dates=np.array([float(p["ephemeris_time_s"]) for p in knots])
        assert (np.diff(dates)>0).all() or (np.diff(dates)<0).all()
        sun=np.array([[float(p["sun_"+k+"_m"]) for k in "xyz"] for p in knots])
        radius=np.degrees(np.arcsin(695700000./np.linalg.norm(sun,axis=1)))
        assert ((radius>.24)&(radius<.30)).all()
        layers=[tr.aligned(all_layers[key+k],grid) for k in ("product","illumination","sun_margin","support")]
        nums=np.zeros(5,"i8")
        blocked=0
        for win,_,_ in tr.tiles(grid,edge=319):
            (_,valid),(label,seen),(angle,known),(flags,recorded)=map(lambda q:geo.pixels(q,win),layers)
            np.testing.assert_array_equal(valid,seen)
            assert not np.any(valid & ~recorded)
            assert np.all(np.isin(label[valid],list(solar["codes"].values())))
            np.testing.assert_array_equal(valid&(label!=3),known)
            assert not np.any(known&(flags&(1|2|8|16|32|64|128|256)>0))
            assert np.all(angle[label==1]>radius.min()-.0001)
            assert np.all(angle[label==2]<-radius.min()+.0001)
            assert np.all(np.abs(angle[label==4])<radius.max()+.0001)
            nums+=np.bincount(label[valid].astype(int),minlength=5)
            if traced:
                view,inside=geo.pixels(sight,win)
                blocked+=np.count_nonzero(valid & inside & (label==2) & (view==1))
            else:
                assert not np.any(recorded & ((flags & (512|1024))!=0))
        assert nums.sum()==support["available"]
        assert nums[0]==0 and solar["counts"]=={k:int(nums[v]) for k,v in solar["codes"].items()}
        print(frozen["images"][step["index"]]["product_id"],solar["counts"],"shadow/clear_view",blocked if traced else "not evaluated")


def change(base,before,after):
    a,_,old=display.read_run(base,before)
    b,stats,new=display.read_run(base,after)
    assert a["grids"]==b["grids"]
    assert a["options"]|{"sun_guided":True}==b["options"] and not a["options"].get("sun_guided")
    for s,t in zip(a["scenes"],b["scenes"],strict=True):
        assert dict(t,files={k:v for k,v in t["files"].items() if k!="illumination"})==s
    assert a["upstream"]["files"]==[x for x in b["upstream"]["files"] if x["role"]!="illumination"]
    images=display.open_images(b,stats)
    w=b["options"]["feather_px"]
    grid=b["grids"]["output"]
    total=mixed=changes=0
    edges=defaultdict(display.EdgeReport)
    swaps=Counter()
    diff=0.
    for win,outer,core in tr.tiles(grid,edge=317,margin=2*w+display.model.TONE_SUPPORT+4):
        n,m,e=display.replay(images,new,win,outer,core)
        total+=n
        mixed+=m
        diff=max(diff,float(e))
        _,v=geo.pixels(old["product"],win)
        np.testing.assert_array_equal(v,geo.pixels(new["product"],win)[1])
        for key in ("count","observations","fallback"):
            np.testing.assert_array_equal(old[key].ReadAsArray(*win),new[key].ReadAsArray(*win))
        l,r=[q["source"].ReadAsArray(*win) for q in (old,new)]
        switch=v&(l!=r)
        changes+=int(switch.sum())
        sensor=[None]+[q["series"].split("-")[0] for q in stats["sources"]]
        for i,j in zip(l[switch],r[switch],strict=True):
            swaps["same_sensor" if sensor[int(i)]==sensor[int(j)] else sensor[int(j)]]+=1
        display.compare_edges(edges,old,new,win,outer,core)
    assert mixed==stats["counts"]["mixed"]
    print(dict(valid=total,mixed=mixed,main_changes=changes,display_error=diff,solar=stats["solar"],
               switches=dict(swaps),edges={k:v.metrics() for k,v in edges.items()}))


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("PROJ_NETWORK","OFF")
    args=ArgumentParser(description=__doc__)
    args.add_argument("root",type=Path)
    args.add_argument("control",help="Name of the baseline final ortho, or reference to read the frozen reference baseline")
    args.add_argument("lit")
    args.add_argument("--display",action="store_true")
    a=args.parse_args()
    (change if a.display else audit)(a.root.resolve(),a.control,a.lit)
