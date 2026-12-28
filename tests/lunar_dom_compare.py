"""Read back real visual DOM pairs, byte-check sources, and replay all bands.

Use the science GDAL Python with GDAL_PAM_ENABLED=NO. No changes to runs.
The threshold for the large-jump diagnostic is in display units only.
"""
from argparse import ArgumentParser
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"planetary_workbench"))
import dom_render as render
import dom_model as model
import terrain_raster as tr
import production_raster as geo


def checked(path,sha):
    with path.open("rb") as f:
        assert hashlib.file_digest(f,"sha256").hexdigest()==sha,path
    return path


def doc(path):
    return json.loads(path.read_text())


def read_run(root,label):
    ref=doc(root/(label+".json"))
    folder=root/"app"/"production"/ref["task"]/ref["id"]
    plan,state=doc(folder/"snapshot.json"),doc(folder/"state.json")
    assert plan["options"]["mode"]=="dom_fusion" and state["status"]=="succeeded"
    record=state["completed"][-1]
    grid=plan["grids"]["output"]
    files={}
    for item in record["files"]:
        path=checked(folder/"results"/"display"/item["name"],item["sha256"])
        if item["role"]=="weights":
            files["weights"]=gdal.Open(str(path))
        elif path.suffix==".tif":
            files[item["role"]]=tr.aligned(path,grid)
    return plan,record["result"]["display"],files


def open_images(plan,stats):
    data=plan["upstream"]
    by_id={f["id"]:checked(Path(f["path"]),f["sha256"]) for f in data["files"]}
    images=[]
    options=dict(plan["options"],_legacy_box=stats.get("filter_method","running")=="running")
    for item,row in zip(plan["scenes"],stats["sources"],strict=True):
        meta=dict(item,files={k:by_id[v] for k,v in item["files"].items()})
        im=model.Image(meta,dict(grid=plan["grids"]["output"],options=options))
        assert im.meta["product"]==row["product"]
        im.tone={k:row[k] for k in ("zero","range")}
        im.stats=row
        im.offset=row["offset"]
        images.append(im)
    return images


def replay(images,layers,win,outer,core):
    product,ok=geo.pixels(layers["product"],win)
    source=layers["source"].ReadAsArray(*win)
    flags=layers["risk"].ReadAsArray(*win)
    reg=layers["registration"].ReadAsArray(*win)
    mixed=ok&((flags&render.FLAGS["mixed"])>0)
    impossible=sum(render.FLAGS[k] for k in ("manual","disagreement","fallback","registration_unknown","displacement"))
    assert not np.any(mixed&((reg!=1)|((flags&impossible)>0)))
    checked="seam_code" in layers
    if checked:
        partner,active=geo.pixels(layers["partner"],win)
        reason,tested=geo.pixels(layers["seam_code"],win)
        displacement,measured=geo.pixels(layers["seam_shift"],win)
        gradient,present=geo.pixels(layers["seam_gradient"],win)
        assert np.all(active[mixed]) and np.all(source[mixed]!=partner[mixed])
        assert np.array_equal(measured,present) and np.all(measured[mixed])
        assert np.all(displacement[mixed]<=images[0].options["max_shift_px"]+1.e-6)
        assert np.all(gradient[mixed]>=.4-1.e-6)
        np.testing.assert_array_equal(mixed,tested&(reason==1))
    if "illumination" in layers:
        light,area=geo.pixels(layers["illumination"],win)
        np.testing.assert_array_equal(area,ok)
    weights=layers["weights"]
    required=ok.astype("f8")
    sums=np.zeros((3,*product.shape),"f8")
    restored=np.zeros_like(required)
    physical={}
    for i,im in enumerate(images):
        z,valid,terrain,_=im.read(outer)
        key=im.meta["series"]
        if key not in physical:
            raw,known=geo.pixels(layers[key],win)
            ids,present=geo.pixels(layers[key+"_source"],win)
            np.testing.assert_array_equal(present,known)
            physical[key]=raw,known,ids,np.zeros_like(known)
        raw,known,ids,seen=physical[key]
        who=known&(ids==i+1)
        assert np.all(valid[core][who])
        np.testing.assert_array_equal(raw[who],z[core][who])
        seen|=who
        tone,good,_,_=im.quality(z,valid,terrain)
        bands=render.components(tone,good,im.options["feather_px"],im.options["_legacy_box"])
        for j,freq in enumerate(render.BANDS):
            band=weights.GetRasterBand(3*i+j+1)
            assert band.GetDescription()==im.meta["step"]+"_"+freq
            w=band.ReadAsArray(*win)
            np.testing.assert_array_equal(w!=band.GetNoDataValue(),ok)
            assert np.all((w[ok]>=0)&(w[ok]<=1.000001))
            single=ok&~mixed
            np.testing.assert_array_equal(w[single],(source==i+1)[single])
            assert not np.any(mixed&~good[core]&(w>0))
            if "illumination" in layers:
                local=im.light(win)
                owner=ok&(source==i+1)
                np.testing.assert_array_equal(light[owner],local[owner])
                assert not np.any(mixed&(w>0)&model.incompatible_sun(local,light))
            if checked:
                who=mixed&((source==i+1)|((partner==i+1)&(j<2)))
                np.testing.assert_array_equal(mixed&(w>0),who)
                if j==2:
                    np.testing.assert_array_equal(w[mixed],(source==i+1)[mixed])
            sums[j][ok]+=w[ok]
            restored[ok]+=w[ok].astype(float)*bands[j][core][ok]
    for raw,known,ids,seen in physical.values():
        np.testing.assert_array_equal(known,seen)
    for band in sums:
        np.testing.assert_allclose(band,required,atol=1.e-6,rtol=0)
    expected=255*np.clip(restored[ok],0,1)
    if "unadjusted" in layers:
        frozen,was=geo.pixels(layers["unadjusted"],win)
        delta,have=geo.pixels(layers["tone_shift"],win)
        protected,evidence=geo.pixels(layers["tone_guard"],win)
        assert all(np.array_equal(ok,k) for k in (was,have,evidence))
        np.testing.assert_allclose(frozen[ok],expected,atol=.00015,rtol=0)
        np.testing.assert_array_equal(product[ok],np.clip(frozen[ok]+delta[ok],0,255))
        assert not np.any(ok&(protected!=0)&(delta!=0))
        expected=np.clip(expected+delta[ok],0,255)
    error=np.max(np.abs(product[ok]-expected),initial=0)
    assert error<=.00015,(win,error)
    return int(ok.sum()),int(mixed.sum()),float(error)


class EdgeReport:
    def __init__(self):
        self.hist=np.zeros((2,256),dtype="i8")
        self.jump=np.zeros(2,"f8")
        self.large=np.zeros(2,"i8")

    def add(self,values,mask):
        for i,d in enumerate(values):
            sample=d[mask]
            self.hist[i]+=np.bincount(np.rint(sample).astype("i4"),minlength=256)
            self.jump[i]+=sample.sum(dtype="f8")
            self.large[i]+=int((sample>80).sum())

    def metrics(self):
        n=int(self.hist[0].sum())
        if not n:
            return dict(n=0)
        return dict(n=n,mean=(self.jump/n).round(5).tolist(),
                    p90=[int(np.searchsorted(row.cumsum(),n*.9)) for row in self.hist],
                    over80=self.large.tolist())


def compare_edges(results,before,after,win,outer,core):
    u,m1=geo.pixels(before["product"],outer)
    v,m2=geo.pixels(after["product"],outer)
    np.testing.assert_array_equal(m1,m2)
    a,b=[s["source"].ReadAsArray(*outer) for s in (before,after)]
    for axis,start in ((0,win[1]),(1,win[0])):
        def prev(x):
            return np.roll(x,1,axis=axis)
        mask=(m1&prev(m1))[core]
        if start==0:
            (mask[0,:] if axis==0 else mask[:,0]).fill(False)
        seam0,seam1=((x!=prev(x))[core] for x in (a,b))
        changes=[np.abs(x-prev(x))[core] for x in (u,v)]
        for label,pick in (("before",seam0),("after",seam1),("union",seam0|seam1),
                           ("added",seam1&~seam0),("removed",seam0&~seam1),("stable",~(seam0|seam1))):
            results[label].add(changes,mask&pick)


def compare(root,left,right):
    old,prior,before=read_run(root,left)
    plan,stats,after=read_run(root,right)
    assert old["grids"]==plan["grids"] and old["scenes"]==plan["scenes"]
    assert old["upstream"]==plan["upstream"]
    assert all(old["options"][k]==v for k,v in plan["options"].items() if k not in ('blend','transition','seam_pairs','guard_edges','halo_guard','seam_tone','protect_peaks'))
    grid=plan["grids"]["output"]
    transition=plan["options"].get("transition")
    halo=plan["options"].get("halo_guard")
    guided=plan["options"].get("seam_tone")
    strict=halo and old["options"].get("transition") and not old["options"].get("halo_guard") and not old["options"].get("seam_tone")
    fresh=guided and old["options"].get("transition")
    if fresh:
        exclude=("seam_tone","halo_guard","protect_peaks")
        assert {k:v for k,v in old["options"].items() if k not in exclude}=={k:v for k,v in plan["options"].items() if k not in exclude}
        assert set(after)==(set(before)-{"tone_initial"})|{"tone_review"}
        assert "initial" not in stats["transition"]["profile_filter"]
    if strict:
        assert old["options"]=={k:v for k,v in plan["options"].items() if k!="halo_guard"}
        initial=stats["transition"]["profile_filter"]["initial"]
        for key,v in initial.items():
            if isinstance(v,float):
                np.testing.assert_allclose(v,prior["transition"][key],atol=1e-12)
            else:
                assert prior["transition"][key]==v,(key,v,prior["transition"][key])
        assert set(after)==set(before)|{"tone_initial","tone_review"}
    paircheck=plan["options"].get("seam_pairs")
    assert stats.get("edge_rule")== (model.EDGE_RULE if plan["options"].get("guard_edges") else None)
    rerouted=old["options"].get("guard_edges")!=plan["options"].get("guard_edges")
    for script in (["dom_model.py","dom_render.py"]+(["dom_transition.py"] if transition else [])
                   +(["dom_profiles.py"] if halo or guided else [])+(["dom_seam_tone.py"] if guided else [])+(["dom_pairs.py"] if paircheck else [])):
        checked(Path(render.__file__).with_name(script),plan["algorithm"][script])
    images=open_images(plan,stats)
    results=defaultdict(EdgeReport)
    total=mixed=0
    max_error=0.
    for win,outer,core in tr.tiles(grid,edge=373,margin=2*plan["options"]["feather_px"]+model.TONE_SUPPORT+4):
        n,m,e=replay(images,after,win,outer,core)
        total+=n
        mixed+=m
        max_error=max(max_error,e)
        if strict or fresh or (not rerouted and (transition or paircheck) and old["options"]["blend"]=="adaptive" and not old["options"].get("transition")):
            # The unaltered radiometry and masks on *all* bands are the
            # primary invariant, not just the three values under the cursor.
            for role,ds in before.items():
                if paircheck and not old["options"].get("seam_pairs") and role in (
                        "registration","risk","support","weights","product"):
                    continue
                if fresh and role in ("product","tone_initial","tone_review","tone_shift"):
                    a,ma=geo.pixels(ds,win)
                    b,mb=geo.pixels(after["unadjusted"],win)
                    np.testing.assert_array_equal(ma,mb)
                    continue
                if strict and role=="product":
                    old_z,present=geo.pixels(ds,win)
                    expected,mask=geo.pixels(after["unadjusted"],win)
                    initial,ok=geo.pixels(after["tone_initial"],win)
                    assert np.array_equal(mask,present) and np.array_equal(present,ok)
                    np.testing.assert_array_equal(old_z[ok],np.clip(expected[ok]+initial[ok],0,255))
                    continue
                actual_role="tone_initial" if strict and role=="tone_shift" else role
                other=after["unadjusted" if role=="product" and transition else actual_role]
                assert ds.RasterCount==other.RasterCount
                for i in range(1,ds.RasterCount+1):
                    band,second=ds.GetRasterBand(i),other.GetRasterBand(i)
                    np.testing.assert_array_equal(band.ReadAsArray(*win),second.ReadAsArray(*win),err_msg=role)
                    np.testing.assert_array_equal(band.GetMaskBand().ReadAsArray(*win),second.GetMaskBand().ReadAsArray(*win))
        compare_edges(results,before,after,win,outer,core)
    assert total==stats["eligible"]["valid_pixels"]+stats["counts"]["fallback"]
    assert mixed==stats["counts"]["mixed"]
    return dict(valid=total,mixed=mixed,max_abs_display_error=max_error,
                edges={k:v.metrics() for k,v in results.items()})


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("before")
    p.add_argument("after")
    args=p.parse_args()
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("PROJ_NETWORK","OFF")
    gdal.SetCacheMax(256*1024**2)
    print(json.dumps(compare(args.root.resolve(),args.before,args.after),ensure_ascii=False,allow_nan=False))

