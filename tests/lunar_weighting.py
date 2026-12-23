"""Read-only replay of a small mixed-instrument case, using tuning spots only.

Inputs must be isolated development records, not a final inspection. This
compares local estimates, including a per-fold re-fit of the prior, against
fixed co-located samples. No correction or candidate is applied to a product.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from planetary_workbench import height_residuals as sample,terrain_merge as tm,terrain_model as model
from planetary_workbench import terrain_raster as tr,terrain_prior,terrain_weighting as tw


def load(folder,name):
    assert Path(name).name==name
    info=json.loads((folder/(name+".json")).read_text())
    path=folder/"app"/"production"/info["task"]/info["id"]
    s,r=[json.loads((path/f).read_text()) for f in ("snapshot.json","state.json")]
    assert r["status"]=="succeeded" and info["hash"]==r["hash"]
    return path/"results",s,r


def table(folder,name,parent):
    path,s,r=load(folder,"inspection-"+name+"-tune")
    assert s["laser"]["purpose"]==s["options"]["purpose"]=="tune"
    assert s["upstream"]["id"]==parent and s["options"]["diameter_m"]==0
    assert r["completed"][-1]["result"]["validation"]["purpose"]=="tune"
    with open(path/"residuals/spot-residuals.csv",encoding="utf-8-sig",newline="") as stream:
        rows=list(csv.DictReader(stream))
    assert len(rows)==s["laser"]["n"]
    assert len({(v["id"],v["orbit"])for v in rows})==len(rows)
    return rows


def stats(errors):
    assert np.isfinite(errors).all()
    if not len(errors):
        return {"n":0}
    return dict(n=len(errors),bias=round(errors.mean().item(),5),
                rmse=round(np.sqrt(np.mean(errors**2)).item(),5),
                p95=round(np.percentile(abs(errors),95).item(),5),max=round(np.max(abs(errors)).item(),5))


def evaluate(folder,label):
    base=label+"-aligned"
    path,s,state=load(folder,base)
    g=s["grids"]["output"]
    spacing=g["resolution_m"]
    W,H=g["width"],g["height"]
    assert W*H<=1_000_000
    window=(0,0,W,H)
    groups=[dict(p,files={f["role"]:str(path/step["id"]/f["name"]) for f in step["files"]})
            for p,step in zip(s["groups"],state["completed"])]
    opts=dict(s["options"],weighting="local")
    registration=state["completed"][-1]["result"]["fusion"]["registration"]
    config=tm.calibration(dict(grid=g,options=opts,groups=groups),registration)
    assert config["enabled"],config["issues"]
    sensors=[p["sensor"] for p in groups]
    edges=[tuple((p["sensor"],v) for v in p["observations"]) for p in groups]
    def inputs(win,core):
        return tm.source_weights(groups,registration,win,core,opts["edge_pixels"],config)
    def solve(data,prior):
        z,q,sigma,ang,n,risks,local=data
        return model.combine(z,q,sigma,ang,edges,sensors,opts["conflict_m"],spacing,{},
                             local=dict(local,prior=prior))
    def read(step,role):
        p,r=step
        return tm.read_layer(dict(files={f["role"]:str(p/"merged"/f["name"]) for f in r["completed"][-1]["files"]}),role,window)
    full=inputs(window,np.s_[:,:])
    baseline=read((path,state),"stereo")
    local=solve(full,.5)
    assert np.array_equal(np.isfinite(local["height"]),np.isfinite(baseline))
    for edge in (64,96,128):
        for (x,y,w,h),win,core in tr.tiles(g,edge,margin=max(opts["edge_pixels"],2)):
            item=solve(inputs(win,core),.5)
            cut=np.s_[y:y+h,x:x+w]
            for k in ("height","flags","sources","weights","counts"):
                assert np.array_equal(local[k][(...,*cut)],item[k],equal_nan=True),(k,x,y)
            for k,d in item["diagnostics"].items():
                assert np.array_equal(local["diagnostics"][k][cut],d,equal_nan=True),(k,x,y)
        print("tile",edge,"pixel-equivalent")
    rows=table(folder,base,state["id"])
    def array(key,kind=float):
        return np.asarray([v[key] or np.nan for v in rows],kind)
    L,_,_,T=g["extent"]
    x,y,z,orbits=[array(k,int if k=="orbit" else float) for k in ("x","y","height","orbit")]
    col=(x-L)/spacing-.5
    row=(T-y)/spacing-.5
    def extract(grid):
        return sample.interpolate(grid.astype("f4"),None,col,row,1.,1.,[(0.,0.)])[0]-z
    old=extract(baseline)
    nac=array("nac_dem_minus_lola_m")
    sc=array("shadowcam_dem_minus_lola_m")
    np.testing.assert_allclose(old,array("stereo_dem_minus_lola_m"),atol=1e-7)
    common=np.isfinite(old)&np.isfinite(nac)&np.isfinite(sc)
    def prior(mask):
        i=mask&common
        return terrain_prior.estimate(zip(orbits[i],nac[i].tolist(),sc[i].tolist(),strict=True))["prior"]
    p=prior(common)
    print("overlap",int(common.sum()),"orbits",len(set(orbits[common])),"prior",p)
    tuned=solve(full,p)
    for variant,m in [("local",local),("tune",tuned)]:
        directory,snap,r=load(folder,label+"-"+variant)
        assert snap["options"]["weight_base"]==state["id"]
        for role,out in dict(stereo=m["height"],**m["diagnostics"],**m["by_sensor"]).items():
            a=read((directory,r),role)
            site=np.isfinite(read((directory,r),"decision"))
            assert np.array_equal(out[site].astype("f4"),a[site],equal_nan=True),role
        for role in ("source","risks","disjoint","observations","valid_pairs","nac","shadowcam","fill"):
            assert np.array_equal(read((path,state),role),read((directory,r),role),equal_nan=True),role
        print("replayed",variant,stats(extract(m["height"])[common]))
    def folds(groups,spatial):
        errors=np.full_like(old,np.nan)
        use=np.zeros(len(old),int)
        for k in sorted(set(groups[common])):
            hold=groups==k
            cross=np.isin(orbits,np.unique(orbits[hold]))
            if spatial:
                cx=(k%1000+.5)*500
                cy=(k//1000+.5)*500
                cross|=(abs(x-L-cx)<=350)&(abs(T-y-cy)<=350)
            assert not set(orbits[~cross]).intersection(orbits[hold])
            w=prior(~cross)
            use[hold]+=1
            errors[hold]=extract(solve(full,w)["height"])[hold]
        assert np.all(use[common]==1)
        return errors
    idx={orbit:i%5 for i,orbit in enumerate(sorted(set(orbits)))}
    cv=folds(np.array([idx[i] for i in orbits]),False)
    spatial=folds(((T-y)//500).astype(int)*1000+((x-L)//500).astype(int),True)
    all_good=np.isfinite(old)
    print("overlap before",stats(old[common]),"track CV",stats(cv[common]),"block CV",stats(spatial[common]))
    print("common all before",stats(old[all_good]),"track CV",stats(cv[all_good]))
    orbit_rmse=lambda a,j: np.sqrt(np.mean(a[common&(orbits==j)]**2))
    print("tracks worse",sum(int(orbit_rmse(cv,j)>orbit_rmse(old,j))for j in set(orbits[common])))
    candidate=local["diagnostics"]["candidate"]
    tentative=extract(np.where(np.isfinite(candidate),candidate,local["height"]))
    extra=np.isfinite(tentative)&~all_good
    print("review-only",int(np.isfinite(candidate).sum()),"cells","new spots",stats(tentative[extra]),
          "tracks",len(set(orbits[extra])))
    assert not (np.isfinite(baseline)&np.isfinite(candidate)).any()


if __name__=="__main__":
    gdal.UseExceptions()
    os.environ["GDAL_PAM_ENABLED"]="NO"
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("scratch",type=Path)
    cli.add_argument("--label",default="review")
    args=cli.parse_args()
    root=args.scratch.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
    evaluate(root,args.label)

