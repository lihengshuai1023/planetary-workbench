"""Independent, surveyed horizontal, vertical or 3-D observations.

Earth-style east/north notation is used for the Moon's planetocentric frame.
An XY observation has no radial information. An elevation has no XY value.
"""
import csv

import numpy as np

R=1737400.


def basis(lon,lat):
    """Return a right-handed east,north,up triad at each reference position."""
    a,b=np.deg2rad(lon),np.deg2rad(lat)
    east=np.stack((-np.sin(a),np.cos(a),np.zeros_like(a)),axis=-1)
    up=np.stack((np.cos(a)*np.cos(b),np.sin(a)*np.cos(b),np.sin(b)),axis=-1)
    return np.stack((east,np.cross(up,east),up),axis=-2)


def xyz(g):
    if g["kind"]!="xyz":
        raise ValueError("单景量测须有完整的外部三维地控和标准差")
    return (R+g["height_m"])*basis(g["lon_deg"],g["lat_deg"])[2]


def horizontal(points,frame):
    """Sphere log map into each external reference's tangent plane, in metres."""
    radius=np.linalg.norm(points,axis=1)
    unit=points/radius[:,None]
    axes=frame[:,:2]
    up=frame[:,2]
    uv=(axes@unit[:,:,None])[:,:,0]
    c=np.clip((up*unit).sum(axis=1),-1.,1.)
    if np.any(c<=0.):
        raise ValueError("量测与地控位于不同半球，请核对坐标顺序、正东经及月固框架")
    s=np.linalg.norm(uv,axis=1)
    angle=np.arctan2(s,c)
    f=np.divide(angle,s,out=np.ones_like(s),where=s>1.e-12)
    # d(angle/sin(angle)) / d(cos(angle)) with the zero-distance limit.
    df=np.divide(angle*c-s,s**3,out=np.full_like(s,-1/3),where=s>1.e-5)
    raw=axes*f[:,None,None]+uv[:,:,None]*up[:,None,:]*df[:,None,None]
    derivative=(R/radius)[:,None,None]*(raw@(np.eye(3)-unit[:,:,None]*unit[:,None,:]))
    return R*uv*f[:,None],derivative


class NoTerrain:
    """External-only solve. Keep an empty terrain support table."""
    def __init__(self,n):
        self.active=np.zeros(n,dtype=bool)
        self.outside=self.active.copy()
        self.beta=np.zeros((n,3))
        self.sigma=np.full(n,np.inf)
        self.clearance=np.zeros(n)
        self.evidence=[]
        self.reason=["not_requested"]*n
        self.counts={"not_requested":n}

    def evaluate(self,points,*,strict=True):
        return np.zeros(len(points)),np.zeros_like(points)


class Survey:
    """Point-only blocks to be added before eliminating free ground points."""
    def __init__(self,fit):
        self.idx=np.asarray([i for i,p in enumerate(fit) if p.get("ground")],dtype=int)
        self.g=[fit[i]["ground"] for i in self.idx]
        self.xy=np.asarray([i for i,v in enumerate(self.g) if "lon_deg" in v],dtype=int)
        self.h=np.asarray([i for i,v in enumerate(self.g) if "height_m" in v],dtype=int)
        self.frame=basis([self.g[i]["lon_deg"] for i in self.xy],[self.g[i]["lat_deg"] for i in self.xy])
        self.z=np.asarray([self.g[i]["height_m"] for i in self.h])
        self.sigma=np.array([[g.get("sigma_xy_m",np.inf)]*2+[g.get("sigma_h_m",np.inf)] for g in self.g]).reshape(-1,3)

    def error(self,points):
        x=points[self.idx]
        e=np.zeros_like(x)
        J=np.zeros((len(x),3,3))
        if len(self.xy):
            e[self.xy,:2],J[self.xy,:2]=horizontal(x[self.xy],self.frame)
        if len(self.h):
            r=np.linalg.norm(x[self.h],axis=1)
            e[self.h,2]=r-R-self.z
            J[self.h,2]=x[self.h]/r[:,None]
        return e,J

    def accumulate(self,x,normal,delta,robust):
        error,J=self.error(x)
        e=error/self.sigma
        wh,loss_h=robust(np.abs(e[:,2]),delta)
        wp,loss_p=robust(np.linalg.norm(e[:,:2],axis=1),delta)
        if normal is not None:
            scale=np.sqrt(np.stack((wp,wp,wh),axis=1))
            B=J*(scale/self.sigma)[:,:,None]
            BT=B.transpose(0,2,1)
            normal[0][self.idx]+=BT@B
            normal[3][self.idx]+=(BT@(e*scale)[:,:,None])[:,:,0]
        return loss_p+loss_h


def evaluate(cam,fit,held,shifts,solved,initial,triangulate,stats):
    """Open held ground evidence only after solving both models.

    For one image, report the *native* two-dimensional misclosure alone.
    Multiple images can supply an independent triangulation of a held point.
    """
    table=[]
    records=[p for p in fit+held if p.get("ground")]
    if not records:
        return []
    ix={p["id"]:i for i,p in enumerate(fit)}
    survey=Survey(records)
    singles=np.array([len(p["measures"])==1 for p in records])
    held_multi=[i for i,p in enumerate(records) if p["purpose"]!="fit" and not singles[i]]
    track=np.array([j for j,i in enumerate(held_multi) for m in records[i]["measures"]],dtype=int)
    rows=np.asarray([m for i in held_multi for m in records[i]["measures"]]).reshape(-1,6)
    sc=rows[:,0].astype(int)
    if len(rows):
        rays=cam.evaluate("R",sc,rows[:,1:3])
        valid=np.ones(len(held_multi),dtype=bool)
        valid[track[~np.isfinite(rays).all(axis=1)]]=False
    single_rows=np.asarray([records[i]["measures"][0] for i in np.flatnonzero(singles)]).reshape(-1,6)
    one=single_rows[:,0].astype(int)
    targets=np.array([xyz(records[i]["ground"]) for i in np.flatnonzero(singles)])
    for case,t in shifts.items():
        points=np.full((len(records),3),np.nan)
        for i,p in enumerate(records):
            if p["purpose"]=="fit" and not singles[i]:
                j=ix[p["id"]]
                points[i]=initial[j] if case=="nominal" else solved[case]["xyz"][j]
        px=np.full(len(records),np.nan)
        if len(single_rows):
            pred=cam.evaluate("P",one,targets-t[one])
            px[singles]=np.linalg.norm(pred-single_rows[:,1:3],axis=1)
        if len(rows) and valid.any():
            keep=valid[track]
            mapped=rays[keep].copy()
            mapped[:,:3]+=t[sc[keep]]
            loc=valid.cumsum()-1
            points[np.asarray(held_multi)[valid]]=triangulate(mapped,loc[track[keep]],int(valid.sum()),strict=False)[0]
        # Check failure is a gap in the report, never an input to fitting.
        finite=np.isfinite(points).all(axis=1)
        if len(survey.xy):
            finite[survey.xy]&=(points[survey.xy]*survey.frame[:,2]).sum(axis=1)>0.
        points[~finite]=np.nan
        e=survey.error(points)[0]
        available=np.isfinite(survey.sigma)
        e[~available]=np.nan
        for i,p in enumerate(records):
            g=p["ground"]
            table.append((p["id"],p["purpose"],case,g["id"],g["source"],g["kind"],len(p["measures"]),
                          *e[i],np.linalg.norm(e[i,:2]),px[i]))
    with open("ground.csv","w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(["point_id","purpose","case","ground_id","ground_source","ground_kind","views",
                         "east_m","north_m","height_m","planar_m","single_projection_px"])
        for row in table:
            writer.writerow([*row[:7],*(v if np.isfinite(v) else "" for v in row[7:])])
    result=[]
    for purpose in ("fit","tune","check"):
        rows=[r for r in table if r[1]==purpose]
        if not rows:
            continue
        values=np.asarray([r[7:] for r in rows]).reshape(len(shifts),-1,5)
        common=np.isfinite(values).all(axis=0)
        report=dict(purpose=purpose,count=len(values[0]))
        for i,case in enumerate(shifts):
            report[case]={name:dict(all=stats(values[i,:,k]),shared=stats(values[i,common[:,k],k]))
                            for k,name in enumerate(("east","north","height","planar","pixel"))}
        result.append(report)
    return result
