"""Replay bounded DOM transitions on a second tiling and inspect wide profiles.

Diagnostic for small development fixtures, read-only. All metrics are in
display levels. No independent check points or external truth are read.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

import numpy as np
from osgeo import gdal

import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from lunar_dom_compare import read_run,open_images,render,tr,geo
import dom_transition as dt
import dom_profiles as dp
import dom_seam_tone as tone


def profile(values,width):
    # Keep the two sides separate. The first/last incomplete 4-pixel bins are
    # excluded. In each profile test both peaks and troughs against neighbours.
    full=width//4*4
    blocks=values[:,width-full:width+full].reshape((len(values),full//2,4)).mean(axis=2)
    centre=blocks[:,1:-1]
    return np.minimum(centre-blocks[:,:-2],centre-blocks[:,2:]),blocks


def check_edges(stats,counts,original,adjusted,valid):
    """A region can contain both cameras but have no adjacent cross-camera pixels."""
    assert counts["edges"]==stats["edges"]
    assert counts["worse"]==stats["increased"]
    if counts["edges"]:
        assert counts["over32"]==stats["after"]["over32"]
    else:
        assert stats["before"] is None and stats["after"] is None
        assert not any((counts["worse"],counts["over32"],stats["reduced"],stats["changed"]))
        np.testing.assert_array_equal(original[valid],adjusted[valid])


def inspect(root,label,edge):
    plan,stats,ds=read_run(root,label)
    g=plan["grids"]["output"]
    assert g["width"]*g["height"]<=12_000_000
    inputs=open_images(plan,stats)
    layers=[ds[k] for k in ("unadjusted","baseline","source","risk")]
    second=stats["transition"].get("profile_filter")
    direct=plan["options"].get("seam_tone",False)
    engine=tone.engine(plan["options"]) if direct else dp
    if direct:assert second["parent"]=="unadjusted" and "tone_initial" not in ds
    for win,outer,core in tr.tiles(g,edge=edge,margin=dt.HALO):
        z,d,reasons,ok=dt.tile(*layers,outer,inputs,render.FLAGS,guard_only=direct)
        check=[("tone_guard",reasons)]
        if not direct:check.extend([("tone_initial",d)] if second else [("product",z),("tone_shift",d)])
        for role,expected in check:
            read,valid=geo.pixels(ds[role],win)
            np.testing.assert_array_equal(valid,ok[core])
            np.testing.assert_array_equal(read[valid],expected[core][valid])
    if second:
        totals=Counter()
        pixels=Counter()
        cameras=np.asarray([0]+[1 if im.meta["sensor"]=="nac" else 2 for im in inputs],dtype="u1")
        for win,outer,core in tr.tiles(g,edge=edge,margin=engine.HALO):
            results,ok,local=engine.compute(ds,outer,core,cameras)
            totals.update(local)
            for flag,bit in engine.FLAGS.items():
                pixels[flag]+=int(np.count_nonzero(results["tone_review"][core]&bit))
            for role,expected in results.items():
                read,valid=geo.pixels(ds[role],win)
                np.testing.assert_array_equal(valid,ok[core])
                np.testing.assert_array_equal(read[valid],expected[core][valid],err_msg=f"{role} at {win}")
        assert totals==Counter(second["diagnostics"]),(totals,second["diagnostics"])
        assert pixels==Counter(second["counts"]),(pixels,second["counts"])
    win=(0,0,g["width"],g["height"])
    original,ok=geo.pixels(ds["unadjusted"],win)
    adjusted,visible=geo.pixels(ds["product"],win)
    assert np.array_equal(ok,visible)
    src=np.where(ok,ds["source"].ReadAsArray(),0)
    sensor=np.asarray([""]+[im.meta["sensor"] for im in inputs])[src]
    counts=Counter()
    risks=[]
    pos=np.zeros(ok.shape,bool)
    for axis in (0,1):
        j,k=dp.adjacent(src,1-axis,axis)
        seam=(src[j]!=0)&(src[k]!=0)&(sensor[j]!=sensor[k])
        pos[j]|=seam
        pos[k]|=seam
    close=dt.distance(pos)<=12
    detail=np.zeros(2,"f8")
    for axis in (0,1):
        j,k=dp.adjacent(src,1-axis,axis)
        a=np.abs(original[j]-original[k])
        b=np.abs(adjusted[j]-adjusted[k])
        strong=close[j]&close[k]&(src[j]==src[k])&(src[j]!=0)&(a>16)
        detail+=np.array([x[strong].sum(dtype="f8") for x in (a,b)])
        seam=(src[j]!=0)&(src[k]!=0)&(sensor[j]!=sensor[k])
        counts["worse"]+=int(np.count_nonzero(seam&(b>a+.01)))
        counts["over32"]+=int(np.count_nonzero(seam&(b>32)))
    for axis in (0,1):
        a,b,s,idmap=[field.T if axis==0 else field for field in (original,adjusted,sensor,src)]
        y,x=np.nonzero((s[:,1:]!=s[:,:-1])&(idmap[:,1:]!=0)&(idmap[:,:-1]!=0))
        counts["edges"]+=len(y)
        for width in (12,30):
            valid=(x>=width-1)&(x+width<a.shape[1])
            yy=y[valid]
            center=x[valid]
            ii=center[:,None]+np.arange(1-width,width+1)
            labels=idmap[yy[:,None],ii]
            continuous=(labels[:,:width]==labels[:,0,None]).all(axis=1)&(labels[:,width:]==labels[:,-1,None]).all(axis=1)
            yy,center,ii=yy[continuous],center[continuous],ii[continuous]
            counts[f"complete_{width}"]+=len(yy)
            if not len(yy):
                continue
            samples=[layer[yy[:,None],ii].astype("f8") for layer in (a,b)]
            for sign in (1,-1):
                old,v0=profile(sign*samples[0],width)
                new,v1=profile(sign*samples[1],width)
                # A previously monotone neighbourhood gained a turn >=4.
                for row,idx in zip(*np.where((old<=0)&(new>4)),strict=True):
                    cy,cx=(center[row],yy[row]) if axis==0 else (yy[row],center[row])
                    counts[f"new_{width}"]+=1
                    if len(risks)<10:
                        risks.append(dict(column0=int(cx),row0=int(cy),axis=axis,radius=width,
                                          bin_index=int(idx+1),before=(v0[row]*sign).round(2).tolist(),
                                          after=(v1[row]*sign).round(2).tolist()))
    check_edges(stats["transition"],counts,original,adjusted,ok)
    # Check orthogonal gradient vectors on an unchanged, valid primary label.
    s=src[:-1,:-1]
    mask=(s!=0)&(s==src[1:,:-1])&(s==src[:-1,1:])
    motion=original!=adjusted
    mask&=motion[:-1,:-1]|motion[1:,:-1]|motion[:-1,1:]
    def gradient(z):
        y=z[:-1,:-1][mask]
        return np.stack([z[1:,:-1][mask]-y,z[:-1,1:][mask]-y]).astype("f8")
    u,v=gradient(original),gradient(adjusted)
    norm=np.linalg.norm(u)*np.linalg.norm(v)
    return dict(replay_edge=edge,counts=dict(counts),possible_halos=risks,
                fixed_strong_ratio=float(detail[1]/detail[0]) if detail[0] else None,
                gradient_cosine=float(np.sum(u*v)/norm) if norm else None)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("label")
    p.add_argument("--edge",type=int,choices=(128,256,333,384,512,623,640,768,4096),default=256)
    args=p.parse_args()
    gdal.UseExceptions()
    gdal.SetCacheMax(200*1024**2)
    print(json.dumps(inspect(args.root,args.label,args.edge)))
