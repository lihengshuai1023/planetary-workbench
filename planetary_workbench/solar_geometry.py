"""Line-time Sun vectors from the same attached ISIS camera as the ortho.

All rows use the original 0-based pixel centres. The camera translation is
applied in the inverse mapping to line time, never to a Moon-fixed Sun vector.
"""
import csv
import math
import re

MAX_PVL=1024*1024
NUM=r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"


def coordinates(samples,lines):
    # Endpoints avoid extrapolating from a scene-wide average. For a pushbroom
    # exposure all samples on a single line use the same time.
    return [(int((samples+1)//2),i+1) for i in sorted({round(k*(lines-1)/8) for k in range(9)})]


def scalar(group,key,unit=""):
    tail=r"\s*<"+unit+">" if unit else ""
    hit=re.findall(r"^\s*"+key+r"\s*=\s*("+NUM+r")"+tail+r"\s*$",group,re.I|re.M)
    if len(hit)!=1:
        return None
    val=float(hit[0])
    return val if math.isfinite(val) else None


def ephemeris(pvl,positions):
    groups=re.findall(r"^\s*Group\s*=\s*GroundPoint\b(.*?)^\s*End_Group\b",pvl,re.S|re.I|re.M)
    if len(groups)!=len(positions):
        raise ValueError("太阳位置报告与请求行数不符")
    knots=[]
    confirmed=0
    for text,(sample,line) in zip(groups,positions,strict=True):
        if scalar(text,"Sample")!=sample or scalar(text,"Line")!=line:
            raise ValueError("太阳位置对应的原始行列与相机不一致")
        row=dict(line0=line-1,sample0=sample-1,et_s=scalar(text,"EphemerisTime","seconds"),
                 sun_m=None,checked=False)
        knots.append(row)
        found=re.findall(r"^\s*SunPosition\s*=\s*\(([^()]*)\)\s*<km>\s*$",text,re.I|re.M)
        if len(found)!=1 or row["et_s"] is None:
            continue
        parts=[v.strip() for v in found[0].split(",")]
        if len(parts)!=3 or not all(re.fullmatch(NUM,v) for v in parts):
            continue
        x,y,z=(float(v)*1000. for v in parts)
        length=math.hypot(x,y,z)
        if not 1.4e11<length<1.6e11:
            raise ValueError("日月距离异常，请核对相机参考系与千米单位")
        lat=scalar(text,"SubSolarLatitude","DEGREE")
        lon=scalar(text,"SubSolarLongitude","DEGREE")
        if lat is not None and lon is not None:
            error=(math.degrees(math.atan2(y,x))-lon+180.)%360.-180.
            if abs(error)>.01 or abs(math.degrees(math.asin(z/length))-lat)>.01:
                raise ValueError("月固太阳向量与日下点不一致")
            row["checked"]=True
            confirmed+=1
        row["sun_m"]=[x,y,z]
    if confirmed<2:
        raise ValueError("可交叉核对的日下点少于两个")
    good=[r for r in knots if r["sun_m"]]
    change=[b["et_s"]-a["et_s"] for a,b in zip(good,good[1:])]
    if not all(math.isfinite(t) and 0<abs(t)<3600 and t*change[0]>0 for t in change):
        raise ValueError("推扫时刻不连续，请核对相机时间表")
    for a,b,dt in zip(good,good[1:],change):
        if math.dist(a["sun_m"],b["sun_m"])>1.e6*abs(dt)+10:
            raise ValueError("月固太阳位置随行时跳变")
    return knots


def acquire(ctx,req):
    from .production_tools import ToolError
    coords=coordinates(req["samples"],req["lines"])
    (ctx.work/"sun-points.csv").write_text("".join(f"{x},{y}\n" for x,y in coords),encoding="ascii")
    ctx.save(activity="按原始推扫行读取月固太阳位置")
    records=[]
    message=""
    try:
        ctx.command("campt","from=camera.cub","to=sun.pvl","format=pvl","append=false",
                    "allowoutside=false","coordlist=sun-points.csv","coordtype=image","allowerror=true")
        path=ctx.work/"sun.pvl"
        if not path.is_file() or not 0<path.stat().st_size<MAX_PVL:
            raise ValueError("缺少有效太阳位置报告")
        records=ephemeris(path.read_text(encoding="utf8"),coords)
    except ToolError:
        message="campt 未取得拍摄时太阳位置，本景光照未核验"
    except (ValueError,UnicodeError) as exc:
        message=str(exc)
    with (ctx.work/"sun-samples.csv").open("w",encoding="utf8",newline="") as out:
        f=csv.writer(out)
        f.writerow(["sample0","line0","ephemeris_time_s","sun_x_m","sun_y_m","sun_z_m","subsolar_checked"])
        for row in records:
            f.writerow([row["sample0"],row["line0"],row["et_s"],*(row["sun_m"] or [None]*3),int(row["checked"])])
    return dict(distance_m=ctx.opts["sun_m"],source="ISIS campt · SunPosition",knots=records,warning=message)
