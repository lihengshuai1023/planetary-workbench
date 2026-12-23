"""Paired comparisons of existing DEM validation tables. No laser DB access.

Both inputs were exported in the frozen group, cell and spot order. Stream the
rows in lockstep. Multiple laser returns in one raster cell stay separate.
"""
from contextlib import ExitStack
import csv
import itertools
import math
import shutil
import tempfile

import numpy as np


IDENTITY = ("id,orbit,product,version,channel,utc,quality,lon,lat,x,y,height,cell,solar,slope,"
            "pixel_row_0,pixel_col_0").split(",")
ROLES = ("product","stereo","nac","shadowcam")
MISSING = {"outside","edge","missing_cell","missing_neighbour"}
PURE = "stereo"
EPS = 1.e-8


def read_value(row,index):
    state,value=row[index],row[index+2]
    if state in MISSING and not value and not row[index+1]:
        return None
    if state!="valid" or not value or not row[index+1]:
        raise ValueError("逐光斑取样状态与高差不一致")
    z=float(value)
    if not math.isfinite(z) or not math.isclose(float(row[11])+z,float(row[index+1]),abs_tol=1e-7):
        raise ValueError("逐光斑高差与原表高程不一致")
    return z


class Accumulator:
    """Keep exact quantiles within a bounded working set, even for large groups."""

    def __init__(self,stack,n):
        self.n=0
        self.data=np.empty((2,min(n,65536)),"f8")
        self.disk=([stack.enter_context(tempfile.TemporaryFile()) for _ in range(2)]
                   if n>self.data.shape[1] else None)

    def append(self,x,y):
        i=self.n%self.data.shape[1]
        self.data[0,i],self.data[1,i]=x,y
        self.n+=1
        if self.disk and i==self.data.shape[1]-1:
            for f,z in zip(self.disk,self.data):
                z.tofile(f)

    def metrics(self,i):
        if not self.n:
            return None
        if self.disk:
            f=self.disk[i]
            self.data[i,:self.n%self.data.shape[1]].tofile(f)
            f.seek(0)
            v=np.fromfile(f,dtype="f8",count=self.n)
            if len(v)!=self.n:
                raise ValueError("未能完整复核高差的分布")
        else:
            v=self.data[i,:self.n]
        median=float(np.median(v,overwrite_input=True))
        # v is no longer needed in observation order after all groups were recorded.
        nmad=float(1.4826*np.median(np.abs(v-median),overwrite_input=True))
        bias=float(v.mean())
        rmse=math.sqrt(float(v@v)/self.n)
        lo,hi=float(v.min()),float(v.max())
        np.abs(v,out=v)
        mae=float(v.mean())
        p90,p95=map(float,np.percentile(v,[90,95],overwrite_input=True))
        return dict(bias=bias,rmse=rmse,mae=mae,median=median,nmad=nmad,p90=p90,p95=p95,
                    minimum=lo,maximum=hi)


class Bucket:
    """Small, merge-free statistics for one common orbit, cell or support class."""

    def __init__(self):
        self.n=self.q0=self.q1=0
        self.loss=self.gain=0
        self.worst=self.best=None

    def record(self,x,y,row=None):
        if x is None or y is None:
            self.loss+=int(x is not None)
            self.gain+=int(y is not None)
            return
        self.n+=1
        self.q0+=x*x
        self.q1+=y*y
        if row is not None:
            d=abs(y)-abs(x)
            if d>EPS and (not self.worst or d>self.worst["delta"]):
                self.worst=location(row,x,y,d)
            if d<-EPS and (not self.best or d<self.best["delta"]):
                self.best=location(row,x,y,d)

    def summary(self):
        return dict(n=self.n,lost=self.loss,gained=self.gain,
                    rmse_a=math.sqrt(self.q0/self.n) if self.n else None,
                    rmse_b=math.sqrt(self.q1/self.n) if self.n else None)


def location(row,x,y,d):
    return dict(spot=row[0],orbit=int(row[1]),x=float(row[9]),y=float(row[10]),
                a=x,b=y,delta=d)


class Pair:
    def __init__(self,stack,n,role):
        self.role=role
        self.values=Accumulator(stack,n)
        self.counts=[0,0,0,0]
        self.better=self.worse=0
        self.previous=None
        self.orbit=Bucket()
        self.n=self.q0=self.q1=0
        self.better_orbits=self.worse_orbits=0

    def finish_orbit(self):
        orbit=self.orbit
        if orbit.n:
            self.n+=1
            self.q0+=orbit.q0/orbit.n
            self.q1+=orbit.q1/orbit.n
            change=math.sqrt(orbit.q1/orbit.n)-math.sqrt(orbit.q0/orbit.n)
            self.better_orbits+=int(change<-EPS)
            self.worse_orbits+=int(change>EPS)
        self.orbit=Bucket()

    def record(self,orbit,x,y):
        self.counts[int(x is not None)+2*int(y is not None)]+=1
        if x is None or y is None:
            return
        if self.previous!=orbit:
            self.finish_orbit()
            self.previous=orbit
        self.orbit.record(x,y)
        self.values.append(x,y)
        d=abs(y)-abs(x)
        self.better+=int(d<-EPS)
        self.worse+=int(d>EPS)

    def report(self):
        self.finish_orbit()
        neither,lost,gained,common=self.counts
        return dict(role=self.role,neither=neither,lost=lost,gained=gained,common=common,
                    better=self.better,worse=self.worse,orbits=self.n,
                    orbit_better=self.better_orbits,orbit_worse=self.worse_orbits,
                    orbit_rmse_a=math.sqrt(self.q0/self.n) if self.n else None,
                    orbit_rmse_b=math.sqrt(self.q1/self.n) if self.n else None,
                    a=self.values.metrics(0),b=self.values.metrics(1))


def schema(header):
    if header[:len(IDENTITY)]!=IDENTITY or len(header)!=len(set(header)) or "source" not in header:
        raise ValueError("逐光斑表缺少身份、格网或支撑信息")
    fields={}
    for role in ROLES:
        key=role+"_status"
        if key in header:
            i=header.index(key)
            if header[i+1:i+3]!=[role+"_height_m",role+"_dem_minus_lola_m"]:
                raise ValueError("逐光斑高差字段不匹配")
            fields[role]=i
    return fields,header.index("source")


def compare(task):
    n=task["n"]
    if type(n) is not int or not 1<=n<=12_000_000:
        raise ValueError("光斑数量与当前支持的点表范围不符")
    cells={}
    groups={k:Bucket() for k in ("pure","same_fill","changed")}
    with ExitStack() as stack:
        readers=[csv.reader(stack.enter_context(open(t["path"],newline="",encoding="utf-8-sig")))
                 for t in task["tables"]]
        headers=[next(r,[]) for r in readers]
        (a,sa),(b,sb)=map(schema,headers)
        roles=[k for k in ROLES if k in a and k in b]
        if not roles or roles[0]!="product":
            raise ValueError("两份逐光斑表都需要主产品的取样记录")
        if n>65536 and shutil.disk_usage(tempfile.gettempdir()).free<n*len(roles)*16+256*1024**2:
            raise ValueError("临时盘空间不足，无法精确计算同点高差分位数")
        pairs=[(Pair(stack,n,k),a[k],b[k]) for k in roles]
        count=0
        previous=None
        orbits=set()
        for r,s in itertools.zip_longest(*readers):
            count+=1
            if (not r or not s or count>n or len(r)!=len(headers[0]) or len(s)!=len(headers[1])
                    or r[:len(IDENTITY)]!=s[:len(IDENTITY)] or not r[0]):
                raise ValueError("光斑编号、坐标、原始高程或冻结顺序不一致，无法逐点比较")
            orbit=int(r[1])
            if orbit!=previous:
                if orbit in orbits:
                    raise ValueError("逐点表的整轨分组不连续")
                orbits.add(orbit)
                previous=orbit
            cell=int(r[12])
            if not 0<=cell<256:
                raise ValueError("逐点表的分区超出范围")
            if cell not in cells:
                cells[cell]=Bucket()
            for pair,i,j in pairs:
                x=read_value(r,i)
                y=read_value(s,j)
                pair.record(orbit,x,y)
                if pair.role=="product":
                    cells[cell].record(x,y,r)
                    if x is not None and y is not None:
                        source="pure" if r[sa]==s[sb]==PURE else "same_fill" if r[sa]==s[sb] else "changed"
                        groups[source].record(x,y)
        if count!=n or len(orbits)!=task["orbits"]:
            raise ValueError("逐光斑表行数或轨道数与冻结时不同")
        return dict(n=n,orbits=len(orbits),purpose=task["purpose"],diameter=task["diameter"],
                    layers=[p.report() for p,_,_ in pairs],support={k:g.summary() for k,g in groups.items()},
                    cells=[dict(cell=k,**c.summary(),best=c.best,worst=c.worst) for k,c in sorted(cells.items())])

