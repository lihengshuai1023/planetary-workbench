"""Confirm an unprojectable ray has no terrain support in a local polar ISIS DEM.

Only a missing-surface diagnostic is eligible. Conservative interval boxes
cover the whole near-side segment within the accepted lunar height envelope.
When a coarse interval and a terrain patch overlap, subdivide the same
ray segment. Any possible intersection left after refinement, or a budget
overrun, remains inconclusive. A scoped orthoprojection can also make
a separate, weaker claim: a missing ray is far outside the padded output
throughout the entire height interval, even if the camera DEM has data.
"""
import json
import math
from pathlib import Path
import re

R=1737400.
HEIGHT=25000.
STEPS=32
MAX_SPLITS=3


def rays(text,points):
    records=[]
    chunks=re.split(r"(?im)^[ \t]*End_Group[ \t]*\r?$",text)
    for i,p in enumerate(points):
        if not p.get("error"):
            continue
        raw=chunks[i]
        if "no surface intersection" not in raw.lower():
            return []
        def field(key):
            matches=re.findall(r"(?im)^\s*"+key+r"\s*=\s*(\([^)]+\)(?:[ \t]*<km>)?|[-+\d.eE]+)\s*$",raw)
            if len(matches)!=1:
                raise ValueError("相机报告缺少独立射线")
            return matches[0]
        if (abs(float(field("Sample"))-p["sample"])>1.e-5 or
                abs(float(field("Line"))-p["line"])>1.e-5):
            return []
        where=field("SpacecraftPosition")
        if not where.endswith("<km>"):
            return []
        v=[1000*float(c) for c in where.split(")")[0][1:].split(",")]
        u=list(map(float,field("LookDirectionBodyFixed")[1:-1].split(",")))
        if (len(v)!=3 or len(u)!=3 or not all(map(math.isfinite,v+u)) or
                not R+HEIGHT<math.hypot(*v)<1.e7 or abs(math.hypot(*u)-1)>1e-7):
            return []
        records.append(dict(index=i,origin=v,direction=u))
    return records


def boxes(v,u,sign,steps=STEPS,first=0,last=None):
    norm=math.hypot(*u)
    u=tuple(c/norm for c in u)
    d=sum(a*b for a,b in zip(v,u))
    r2=sum(a*a for a in v)
    if d>=0 or d*d+(R-HEIGHT)**2<=r2:
        raise ValueError("视线与基准月球的近侧交点不明确")
    previous=None
    for i in range(first,(steps if last is None else last)+1):
        radius=R-HEIGHT+i*2*HEIGHT/steps
        t=-d-math.sqrt(d*d+radius**2-r2)
        x,y,z=(a+t*b for a,b in zip(v,u))
        if sign*z<.7*radius:
            raise ValueError("视线超出极区可诊断范围")
        if previous:
            r0,x0,y0,z0=previous
            # Polar stereographic with lon0=0. Use interval bounds on
            # radius + sign*z across the entire line segment.
            den=(r0+min(sign*z0,sign*z),radius+max(sign*z0,sign*z))
            xs=[2*R*e/k for e in (y0,y) for k in den]
            ys=[-sign*2*R*e/k for e in (x0,x) for k in den]
            yield min(xs),min(ys),max(xs),max(ys)
        previous=radius,x,y,z


def outside_output(ray,sign,grid):
    """Lower bound on distance to the entire output, including holes."""
    if not grid or grid.get("radius_m")!=R or sign not in (1,-1):
        return None
    proj=f"+proj=stere +lat_0={90*sign} +k=1 +lon_0=0 +R=1737400 +units=m +no_defs"
    if grid.get("proj")!=proj:
        return None
    left,bottom,right,top=grid["extent"]
    scale=grid["resolution_m"]
    if (not all(math.isfinite(x) for x in (left,bottom,right,top,scale)) or
            left>=right or bottom>=top or scale<=0):
        return None
    # Allow for tile and interpolation halos and rounding. For oblique views
    # the lower bound must hold for every part of the near-side ray.
    clearance=max(1000.,32*scale)
    nearest=math.inf
    for x0,y0,x1,y1 in boxes(ray["origin"],ray["direction"],sign):
        lower=math.hypot(max(0.,left-x1,x0-right),max(0.,bottom-y1,y0-top))
        if lower<=clearance:
            return None
        nearest=min(nearest,lower)
    if not math.isfinite(nearest):
        return None
    return dict(index=ray["index"],min_distance_m=math.floor(nearest),guard_m=clearance,
                height_bounds_m=[-HEIGHT,HEIGHT])


def verify(ctx,path,text,report):
    try:
        missing=rays(text,report["points"])
    except (ValueError,IndexError):
        return False
    if not missing or report["status"]!="partial":
        return False
    # Preserve the shape model and measure the CUB as-is. No ellipsoid
    # substitution, filling or modification of a production camera.
    payload=dict(path=path,rays=missing)
    if (ctx.opts["mode"]=="ortho" and not ctx.plan.get("camera_solution")
            and report["measured"]>=len(missing) and report["measured"]>=4):
        # Never apply this test to camera-only products, stereo windows or
        # corrected rays not measured by campt.
        g=ctx.plan["grids"]["output"]
        payload["output"]={k:g[k] for k in ("proj","extent","resolution_m","radius_m")}
    (ctx.work/"shape-check.json").write_text(json.dumps(payload))
    ctx.command("python","-I","-B",str(Path(__file__).resolve()))
    answer=json.loads((ctx.work/"shape-result.json").read_text())
    if not answer.get("confirmed"):
        return False
    outside={r["index"]:r for r in answer.get("outside",[])}
    for ray in missing:
        k=ray["index"]
        if k in outside:
            report["points"][k].update(reason="outside_output",bounds=outside[k])
        else:
            report["points"][k]["reason"]="no_terrain_support"
    report["terrain_gaps"]=len(missing)-len(outside)
    report["scope"]="partial_terrain"
    report["terrain_test"]="near_side_adaptive_v2"
    if outside:
        report.update(outside_output=len(outside),terrain_test="near_side_ortho_v3")
    return True


def _missing(req,outside=None):
    import numpy as np
    from osgeo import gdal
    gdal.UseExceptions()
    gdal.SetCacheMax(96*1024**2)
    ds=gdal.OpenEx(req["path"],gdal.OF_READONLY|gdal.OF_RASTER,allowed_drivers=["ISIS3"])
    s=ds.GetSpatialRef()
    if (not s or s.GetAttrValue("PROJECTION")!="Polar_Stereographic" or
            abs(s.GetSemiMajor()-R)>.0001 or abs(s.GetSemiMinor()-R)>.0001 or
            s.GetLinearUnits()!=1 or abs(s.GetProjParm("latitude_of_origin"))!=90 or
            s.GetProjParm("scale_factor",1)!=1 or any(s.GetProjParm(k,0)!=0 for k in
                ("central_meridian","false_easting","false_northing"))):
        return False
    sign=1 if s.GetProjParm("latitude_of_origin")>0 else -1
    x,dx,b,y,d,dy=ds.GetGeoTransform()
    band=ds.GetRasterBand(1)
    if b or d or dx<=0 or dy>=0 or ds.RasterCount!=1 or band.DataType!=gdal.GDT_Float32:
        return False
    if band.GetScale() not in (None,1.) or band.GetOffset() not in (None,0.):
        return False
    cells=0
    # An output-only waiver is distinct from a check that could not run.
    class Inconclusive(Exception):
        pass
    def absent(r,steps,first,last,depth):
        nonlocal cells
        spans=boxes(r["origin"],r["direction"],sign,steps,first,last)
        for k,(left,bottom,right,top) in enumerate(spans,first):
            c=max(0,math.floor((left-x)/dx)-2)
            a=max(0,math.floor((top-y)/dy)-2)
            w=min(ds.RasterXSize,math.ceil((right-x)/dx)+2)-c
            h=min(ds.RasterYSize,math.ceil((bottom-y)/dy)+2)-a
            if min(w,h)<=0:
                continue
            if w*h>2_000_000:
                if not depth:
                    raise Inconclusive
                if absent(r,steps*4,k*4,(k+1)*4,depth-1):
                    continue
                return False
            cells+=w*h
            if cells>64_000_000:
                raise Inconclusive
            data=band.ReadAsArray(c,a,w,h)
            # ISIS radius CUB, metres. A ray can enter a populated patch
            # only far below or above its surface. The full patch including
            # a two-pixel halo bounds any bilinear interpolation. Include
            # margin for coordinate rounding. Unexpected units fail closed.
            valid=data[np.isfinite(data)&(np.abs(data)<1.e29)]
            if not valid.size:
                continue
            lo,hi=float(valid.min()),float(valid.max())
            if lo<R-HEIGHT or hi>R+HEIGHT:
                raise Inconclusive
            start=R-HEIGHT+k*2*HEIGHT/steps
            if hi>=start-10 and lo<=start+2*HEIGHT/steps+10:
                # A slanting ray may touch a populated pixel's bounding box
                # hundreds of metres above it. Bound all four subintervals,
                # retaining both the vertical margin and interpolation halo.
                if not depth or not absent(r,steps*4,k*4,(k+1)*4,depth-1):
                    return False
        return True
    proofs=[]
    try:
        for ray in req["rays"]:
            if absent(ray,STEPS,0,STEPS,MAX_SPLITS):
                continue
            proof=outside_output(ray,sign,req.get("output")) if outside is not None else None
            if proof is None:
                return False
            proofs.append(proof)
    except Inconclusive:
        return False
    if outside is not None:
        outside.extend(proofs)
    return bool(req["rays"])


if __name__=="__main__":
    request=json.loads(Path("shape-check.json").read_text())
    outside=[]
    try:
        result=_missing(request,outside)
    except (RuntimeError,ValueError):
        result=False
    Path("shape-result.json").write_text(json.dumps(dict(confirmed=result,outside=outside if result else [])))
