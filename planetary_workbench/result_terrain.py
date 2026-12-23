"""Local lunar surface inspection. All vertices come from pixel centres.

The coarse interior and full resolution NoData boundary share the very same
edge vertices. Never connect a cell on the basis of just four coarse samples.
"""
from collections import defaultdict
import base64
import math

import numpy as np

if __package__:
    from . import result_raster as rr
else:
    import result_raster as rr


MAX_PIXELS=8_388_608
MAX_TRIANGLES=260_000
MAX_SEGMENTS=126_000
MAX_LINES=12_000


def window(req,allow_empty=False):
    e=req["entry"]
    x,y,w,h=win=req["window"]
    if e["layer"]["type"]!="elevation" or min(w,h)<2:
        raise ValueError("请选取至少 2 × 2 像元的高程图层范围")
    if max(w,h)>8192 or w*h>MAX_PIXELS:
        raise ValueError("本次视窗过大，请放大地图后刷新。单次最多 838 万像元，每边最多 8192 格")
    z,ok=rr.read(e,win)
    ok &= rr.area_for(e["grid"],win)
    if not ok.any() and not allow_empty:
        raise ValueError("当前视窗内没有研究区高程，请平移到有值区后刷新")
    if (z[ok]<=-rr.R).any():
        raise ValueError("检测到不合理的月面高程，请核对 NoData 和高程基准")
    return z.astype("f8"),ok


def _axis(n,spacing):
    if spacing==1:
        return np.arange(n)
    return np.linspace(0,n-1,max(1,(n-1)//spacing)+1,dtype=int)


def _faces(ok,spacing):
    """Refine mixed cells down to native pixels. Fan adjacent coarse cells
    to their shared boundary to avoid cracks at a change of sampling scale.
    """
    h,w=ok.shape
    xx,yy=_axis(w,spacing),_axis(h,spacing)
    # All pixels in closed [left,right] × [top,bottom], including shared edges.
    complete=ok[:-1,:-1]&ok[1:,:-1]&ok[:-1,1:]&ok[1:,1:]
    if not complete.any():
        raise ValueError("缺少连续的 2 × 2 高程支撑，无法构面")
    bad=np.pad(~complete,((1,0),(1,0))).cumsum(axis=0,dtype="i4").cumsum(axis=1,dtype="i4")
    totals=np.diff(np.diff(bad[np.ix_(yy,xx)],axis=1),axis=0)
    del bad
    mixed=(totals>0)&(totals<np.diff(yy)[:,None]*np.diff(xx))
    full=totals==0
    sides=np.pad(mixed,1)
    borders=full&(sides[1:-1,2:]|sides[1:-1,:-2]|sides[:-2,1:-1]|sides[2:,1:-1])
    # Only mixed blocks need native quads. Surrounding full blocks use fans.
    regular=full&~borders
    detail=np.repeat(np.repeat(mixed,np.diff(yy),axis=0),np.diff(xx),axis=1)&complete
    n=int((regular.sum()+detail.sum())*2+4*borders.sum())
    if n>MAX_TRIANGLES:
        raise ValueError("空洞边缘需要保留更多细节，请放大到局部范围再查看三维")
    def quad(a,b,c,d):
        return np.concatenate([np.stack([a,d,c],axis=1),np.stack([a,c,b],axis=1)])
    y,x=np.nonzero(regular)
    left,top,right,bottom=xx[x],yy[y]*w,xx[x+1],yy[y+1]*w
    faces=[quad(top+left,top+right,bottom+right,bottom+left)]
    y,x=np.nonzero(detail)
    start=y*w+x
    faces.append(quad(start,start+1,start+w+1,start+w))
    fan=[]
    n-=4*int(borders.sum())
    for j,i in zip(*np.nonzero(borders)):
        x,l,y,b=xx[i],xx[i+1],yy[j],yy[j+1]
        # Axes are at least two pixels apart in a coarse mesh.
        center=(x+l)//2+((y+b)//2)*w
        verts=[y*w+x]
        if sides[j+1,i]:
            verts.extend(r*w+x for r in range(y+1,b))
        verts.append(b*w+x)
        if sides[j+2,i+1]:
            verts.extend(b*w+c for c in range(x+1,l))
        verts.append(b*w+l)
        if sides[j+1,i+2]:
            verts.extend(r*w+l for r in range(b-1,y,-1))
        verts.append(y*w+l)
        if sides[j,i+1]:
            verts.extend(y*w+c for c in range(l-1,x,-1))
        if n+len(fan)+len(verts)>MAX_TRIANGLES:
            raise ValueError("空洞过于密集，请放大到局部范围再查看三维")
        fan.extend((center,verts[k],v) for k,v in enumerate(verts,-1))
    if fan:
        faces.append(np.asarray(fan))
    return np.concatenate(faces)


def _encoded(array,dtype):
    return base64.b64encode(np.asarray(array,dtype).tobytes()).decode("ascii")


def mesh(req):
    z,ok=window(req)
    entry=req["entry"]
    g=entry["grid"]
    x0,y0,w,h=req["window"]
    spacing=1 if w*h<=105_000 or min(w,h)<3 else max(2,math.ceil(max(w,h)/155))
    indices,triangles=np.unique(_faces(ok,spacing).ravel(),return_inverse=True)
    if len(indices)>165_000:
        raise ValueError("三维顶点过多，请放大地图后刷新")
    r,c=np.divmod(indices,w)
    z=z[r,c]
    col,row=x0+c,y0+r
    x,y=rr.coordinates(g,col,row)
    lon,lat=rr.geographic(g,x,y)
    normal=rr._vector(lon,lat)
    a,b=rr.geographic(g,*rr.coordinates(g,x0+(w-1)/2,y0+(h-1)/2))
    u=rr._vector(a,b)
    east=np.array([-math.sin(math.radians(a)),math.cos(math.radians(a)),0.])
    basis=np.stack([east,np.cross(u,east),u]).T
    center=float(np.median(z))
    origin=u*(rr.R+center)
    pos=((rr.R+z)[:,None]*normal-origin)@basis
    if not np.isfinite(pos).all() or np.any(normal@u<.9):
        raise ValueError("该范围超出局部三维视图，请缩小到同一片月面")
    channels=[pos,normal@basis,z,col,row]
    extra=[]
    for name,data in req.get("context",{}).items():
        if name in ("source","fill") and rr.gridsame(g,data["grid"]):
            values=rr.sample_values(data,col,row)
            channels.append(np.where(np.isfinite(values),values,-1))
            extra.append(name)
    return dict(vertices=_encoded(np.column_stack(channels),"<f4"),indices=_encoded(triangles,"<u4"),
                center_m=center,channels=extra,window=req["window"],spacing=spacing,
                vertices_n=len(z),triangles_n=len(triangles)//3,valid=int(ok.sum()),
                range_m=[float(z.min()),float(z.max())],origin=origin.tolist(),basis=basis.tolist(),
                sample_range=np.percentile(z,[2,98]).tolist(),where=[float(a),float(b)])


def stitch(segments):
    """Join exact edge crossings. Keep branches separate at a singular vertex."""
    edges=defaultdict(set)
    for a,b in segments:
        if a!=b:
            edges[a].add(b)
            edges[b].add(a)
    junctions={p for p,lst in edges.items() if len(lst)!=2}
    for start in [p for p in edges if p in junctions]+list(edges):
        while edges[start]:
            line=[start]
            p=start
            while edges[p]:
                q=min(edges[p])
                edges[p].remove(q)
                edges[q].remove(p)
                line.append(q)
                p=q
                if p in junctions or p==start:
                    break
            yield line


def _segments(r,c,values):
    """March a complete native quad using the asymptotic saddle decision."""
    a,b,d,e=values
    points=[]
    for v1,v2,x,y,vertical in ((a,b,c,r,False),(b,d,c+1,r,True),
                               (e,d,c,r+1,False),(a,e,c,r,True)):
        if (v1<0)!=(v2<0):
            t=float(v1/(v1-v2))
            points.append((x,y+t) if vertical else (x+t,y))
    if len(points)==2:
        yield tuple(points)
    elif len(points)==4:
        q=a*d-b*e
        if q==0:
            center=points[0][0],points[1][1]
            for p in points:
                yield p,center
        else:
            t,right,bottom,left=points
            if q>0:
                yield t,right
                yield bottom,left
            else:
                yield t,left
                yield bottom,right


def contour_rows(z,ok,interval,filled=None,limit=MAX_SEGMENTS):
    """Contour cells using (min, max]. Reject cost before allocating linework."""
    valid=ok[:-1,:-1]&ok[:-1,1:]&ok[1:,:-1]&ok[1:,1:]
    low,high=z[ok].min()/interval,z[ok].max()/interval
    if high-low>800 or max(abs(low),abs(high))>=2**35:
        raise ValueError("当前窗口高差过大，请增大等高距或缩小视窗")
    levels=np.floor(np.where(ok,z,0.)/interval).astype("i8")
    crosses={}
    count=0
    for top in range(0,len(valid),256):
        slab=levels[top:top+257]
        corners=(slab[:-1,:-1],slab[:-1,1:],slab[1:,:-1],slab[1:,1:])
        low=np.minimum.reduce(corners)
        high=np.maximum.reduce(corners)
        counts=np.where(valid[top:top+256],high-low,0)
        if count+int(counts.sum())>limit:
            raise ValueError("等高线过密，请增大等高距或放大到局部后刷新")
        for y,x in zip(*np.nonzero(counts)):
            r,c=top+int(y),int(x)
            vals=z[r,c],z[r,c+1],z[r+1,c+1],z[r+1,c]
            fill=bool(filled is not None and filled[r:r+2,c:c+2].any())
            for k in range(int(low[y,x])+1,int(high[y,x])+1):
                level=k*interval
                group=crosses.setdefault((k,fill),[])
                for line in _segments(r,c,[float(v-level) for v in vals]):
                    group.append(line)
                    count+=1
                    if count>limit:
                        raise ValueError("等高线过密，请增加等高距后再试")
    n=0
    for (index,fill),items in sorted(crosses.items()):
        for line in stitch(items):
            n+=1
            if n>MAX_LINES:
                raise ValueError("等高线碎段过多，请增加等高距或在更小的窗口计算")
            yield (index*interval,fill,line)


def contours(req):
    z,ok=window(req)
    filled=None
    fill=req.get("context",{}).get("fill")
    if fill and rr.gridsame(req["entry"]["grid"],fill["grid"]):
        a,known=rr.read(fill,req["window"])
        filled=known&(a>0)
    lines=[]
    interval=req["interval"]
    for height,color,coords in contour_rows(z,ok,interval,filled):
        lines.append([height,color,coords])
    # Native zero-based col,row coordinates avoid rounding projected positions.
    return dict(lines=lines,interval=interval,window=req["window"],fill=filled is not None,
                range_m=[float(np.min(z[ok])),float(np.max(z[ok]))])
