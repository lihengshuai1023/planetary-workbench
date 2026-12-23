"""Limited-range solar horizon estimates on a registered lunar terrain grid.

Uses the solar centre azimuth only. Resolving the vertical solar diameter on
that section is not a ray trace of the entire disk or a permanent shadow map.
"""
import math
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import production_raster as geo,terrain_raster as tr,terrain_worker as ray
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import production_raster as geo
    import terrain_raster as tr
    import terrain_worker as ray

R_SUN=695700000.0  # IAU 2015 B3 nominal solar radius, metres.
CODES=dict(exposed=1,shadow=2,unknown=3,limb=4)
# No decisive label from a filled elevation, conflicting terrain, rejected
# outlier or a cell identified for review. Shared images alone are not a veto.
TERRAIN_VETO=1|2|4|8|128


def positions(knots,line):
    """Interpolate between adjacent verified positions only, without bridging holes."""
    out=np.full((*line.shape,3),np.nan,"f8")
    for a,b in zip(knots,knots[1:]):
        if not (a["sun_m"] and b["sun_m"]):
            continue
        i,j=a["line0"],b["line0"]
        ok=(line>=i)&(line<=j)
        t=((line[ok]-i)/(j-i))[:,None]
        out[ok]=np.asarray(a["sun_m"])*(1.-t)+np.asarray(b["sun_m"])*t
    return out


def horizon(grid,win,window,heights,sun,distance):
    """Compare the local horizon with the topocentric solar centre and limbs.

    Heights and sight lines are in the Moon-fixed frame. Sample a great-circle
    section at <=0.7 DEM cells. Unsupported terrain stops the test. Grazing
    elevations that cannot rule out the global horizon remain unknown.
    """
    x,y,w,h=win
    u,v,_,_=window
    step=grid["resolution_m"]
    left,_,_,top=grid["extent"]
    frame=ray.Frame(grid["proj"])
    code=np.full((h,w),CODES["unknown"],"u1")
    delta=np.full((h,w),np.nan,"f4")
    centre=heights[y-v:y-v+h,x-u:x-u+w]
    row,col=np.nonzero(np.isfinite(centre)&np.isfinite(sun).all(axis=2))
    steps=max(1,math.ceil(distance/(.7*step)))
    if not len(row):
        return code,delta
    # Bilinear interpolation requires all neighbours which carry nonzero
    # weight. A zero-weight missing sample must not generate a false hole.
    support=np.isfinite(heights).astype("f8")
    terrain=np.nan_to_num(heights,nan=0.).astype("f8")
    for begin in range(0,len(row),16384):
        r=row[begin:begin+16384]
        c=col[begin:begin+16384]
        up=frame.unit(left+(x+c+.5)*step,top-(y+r+.5)*step)
        radius=ray.R+centre[r,c].astype("f8")
        to=sun[r,c]-up*radius[:,None]
        z=np.sum(to*up,axis=1)
        flat=to-z[:,None]*up
        length=np.linalg.norm(flat,axis=1)
        tangent=flat/np.maximum(length,1.e-10)[:,None]
        altitude=np.arctan2(z,length)
        semi=np.arcsin(R_SUN/np.linalg.norm(to,axis=1))
        # A vertical ray points off terrain. Keep a protective angular
        # interval even at the zenith or nadir where azimuth is undefined.
        local=np.full(len(r),-np.pi/2)
        upper=altitude+semi
        lower=altitude-semi
        valid=np.ones(len(r),bool)
        active=np.arange(len(r))
        for k in range(1,steps+1):
            if not len(active):
                break
            angle=distance*k/(steps*ray.R)
            sin,cos=math.sin(angle),math.cos(angle)
            mx,my=frame.project(cos*up[active]+sin*tangent[active])
            xy=np.asarray([(top-my)/step-v-.5,(mx-left)/step-u-.5])
            # Trim floating-point noise at the last valid centre.
            rounded=np.rint(xy)
            xy=np.where(np.abs(xy-rounded)<1.e-8,rounded,xy)
            ok=ndi.map_coordinates(support,xy,order=1,mode="constant",cval=0.)>1.-1.e-9
            valid[active[~ok]]=False
            active=active[ok]
            if not active.size:
                break
            neighbour=ray.R+ndi.map_coordinates(terrain,xy[:,ok],order=1,mode="constant",cval=0.)
            elevation=np.arctan2(neighbour*cos-radius[active],neighbour*sin)
            local[active]=np.maximum(local[active],elevation)
            # Keep the first confirmed obstruction even when the ray would
            # later leave the terrain. A truncated ray has no full margin.
            active=active[local[active]<=upper[active]]
        shade=valid&(local>upper)
        light=valid&(lower>np.maximum(0.,local))
        limb=valid&~shade&~light&(np.abs(local-altitude)<=semi)
        code[r[light],c[light]]=CODES["exposed"]
        code[r[shade],c[shade]]=CODES["shadow"]
        code[r[limb],c[limb]]=CODES["limb"]
        # Positive clearance or signed angle to the first blocking horizon.
        resolved=light|shade|limb
        delta[r[resolved],c[resolved]]=np.degrees((altitude-local)[resolved])
    return code,delta


def local_map(req,surface,fill,risks,lines,cell):
    grid=req["dem"]
    cfg=req["solar"]
    step=grid["resolution_m"]
    distance=cfg["distance_m"]
    values=positions(cfg["knots"],lines)
    kind=tr.layer("local-sun.tif",grid,"illumination",req["run_id"],gdal.GDT_Byte)
    margin=tr.layer("local-sun-margin.tif",grid,"sun_margin",req["run_id"],unit="degree")
    pad=math.ceil(distance/step*1.25)+3
    for win,window,core in tr.tiles(grid,edge=256,margin=pad):
        x,y,w,h=win
        z,ok=geo.pixels(surface,window)
        if fill:
            ok&=fill.ReadAsArray(*window)==0
        if risks:
            ok&=(risks.ReadAsArray(*window)&TERRAIN_VETO)==0
        r=np.arange(y,y+h)[:,None]//cell
        c=np.arange(x,x+w)[None,:]//cell
        flags,angle=horizon(grid,win,window,np.where(ok,z,np.nan),values[r,c],distance)
        kind.GetRasterBand(1).WriteArray(flags,x,y)
        tr.write(margin,x,y,angle,np.isfinite(angle))
    kind.FlushCache()
    margin.FlushCache()
    kind=margin=None
    return tr.aligned("local-sun.tif",grid),tr.aligned("local-sun-margin.tif",grid)


def sample(local,dem,cols,rows):
    """Categorical transfer at the containing DEM cell. Never invent 2 m evidence from 10 m terrain."""
    x,y=np.floor(cols).astype(int),np.floor(rows).astype(int)
    ok=(y[:,None]>=0)&(y[:,None]<dem["height"])&(x[None,:]>=0)&(x[None,:]<dem["width"])
    flag=np.full(ok.shape,CODES["unknown"],"u1")
    angle=np.full(ok.shape,np.nan,"f4")
    if ok.any():
        l,t=max(0,int(x.min())),max(0,int(y.min()))
        w,h=min(dem["width"],int(x.max()+1))-l,min(dem["height"],int(y.max()+1))-t
        index=np.ix_(np.clip(y-t,0,h-1),np.clip(x-l,0,w-1))
        flag[ok]=local[0].ReadAsArray(l,t,w,h)[index][ok]
        d,good=geo.pixels(local[1],(l,t,w,h))
        select=ok&good[index]
        angle[select]=d[index][select]
    return flag,angle
