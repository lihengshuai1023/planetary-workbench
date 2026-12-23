"""Resolve LOLA product and orbit identities from versioned source evidence.

ODE point rows carry frame UTC, not an orbit number. A PGDA XYZI identifier
names an RDR product, not a unique point, and is never an orbit number. Check
the RDR dataset, interval, ascending nodes and neighbours before assigning
an orbit. Do not extrapolate the final entry in an orbit file.
"""
from bisect import bisect_left,bisect_right
import csv
from datetime import datetime,timezone
import re

from .domain import ValidationError

RDR=re.compile(r"LOLARDR_([0-9]{9})_DAT")
MONTHS="JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def instant(raw):
    date=datetime.fromisoformat(raw.strip().rstrip("Z"))
    if date.tzinfo is not None or not 2009<=date.year<2100:
        raise ValueError("LOLA 观测时刻须采用 UTC")
    return date.replace(tzinfo=timezone.utc).timestamp()


def ascending(path):
    times=[]
    numbers=[]
    with path.open("r",encoding="ascii") as f:
        if "Event UTC A-NODE" not in f.readline() or "====" not in f.readline():
            raise ValidationError("轨道表应为 NAIF LRO 的升交点轨号表 .nrb")
        for line in f:
            if not line.strip():
                continue
            n,y,m,d,utc=line.split()[:5]
            value=instant(f"{y}-{MONTHS.index(m)+1:02d}-{d}T{utc}")
            orbit=int(n)
            if orbit<=0 or (times and (value<=times[-1] or orbit<=numbers[-1])):
                raise ValidationError("轨号表中升交点顺序异常，请重新获取完整轨道表")
            numbers.append(orbit)
            times.append(value)
    if len(times)<2:
        raise ValidationError("轨道表不足两个升交点，无法界定完整轨道")
    return times,numbers


class Orbits:
    def __init__(self,nrb=None,index=None):
        self.times,self.numbers=ascending(nrb) if nrb else ([],[])
        self.products={}
        self.start=[]
        self.entries=[]
        self.skipped=0
        if index:
            with index.open("r",encoding="ascii",newline="") as stream:
                for line in csv.reader(stream):
                    if len(line)!=13:
                        raise ValidationError("PDS LOLA RDR 目录字段不完整")
                    if line[7].strip()!="LRO-L-LOLA-3-RDR-V1.0" or line[8].strip()!="DATA":
                        continue
                    product=line[4].strip()
                    match=RDR.fullmatch(product)
                    if not match or not line[1].strip().endswith("LOLARDR_"+match[1]+".LBL"):
                        raise ValidationError("PDS 条目的产品编号与标签名不一致")
                    rid=int(match[1])
                    if rid in self.products:
                        raise ValidationError("PDS 目录中一份 RDR 对应多条记录，不能唯一归组")
                    t,u=map(instant,line[9:11])
                    # Bad legacy intervals can otherwise swallow months of
                    # unrelated tracks. Never infer the end from the next file.
                    if not 0<u-t<=12*3600:
                        self.skipped+=1
                        continue
                    entry=(t,u,product,line[5].strip() or None,self._product_orbit(t,u))
                    self.products[rid]=entry
                    self.entries.append(entry)
            if not self.products:
                raise ValidationError("未在索引中找到月球 LOLA RDR 产品")
            self.entries.sort()
            end=0
            self.latest=[]
            for t,u,*_ in self.entries:
                self.start.append(t)
                end=max(u,end)
                self.latest.append(end)

    def _position(self,time):
        i=bisect_right(self.times,time)-1
        if i<0 or i+1>=len(self.times) or self.numbers[i+1]!=self.numbers[i]+1:
            return None
        if min(time-self.times[i],self.times[i+1]-time)<=1:
            return None
        return i

    def _product_orbit(self,t,u):
        # Only one unambiguous near-complete orbit. PGDA southern spots
        # are far from ascending-node boundaries.
        i=self._position((t+u)/2)
        if i is None:
            return None
        span=self.times[i+1]-self.times[i]
        if max(abs(t-self.times[i]),abs(u-self.times[i+1]))>span*.1:
            return None
        return self.numbers[i]

    def at(self,utc):
        time=instant(utc)
        i=self._position(time)
        orbit=self.numbers[i] if i is not None else None
        if not self.entries:
            return orbit,None,None
        candidates=self.entries[bisect_left(self.latest,time):bisect_right(self.start,time)]
        found=[row for row in candidates if row[0]<=time<=row[1]]
        if len(found)!=1:
            return orbit,None,None
        _,_,product,version,assigned=found[0]
        if assigned is not None and assigned!=orbit:
            # Disagreement at an observation boundary must be reviewed.
            orbit=None
        return orbit,product,version

    def by_id(self,rid):
        r=self.products.get(rid)
        return (r[4],r[2],r[3]) if r else (None,None,None)

