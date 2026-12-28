"""Read-only relative camera comparisons on a second set of tune measurements.

Only tune tracks are projected. A shared point is kept/excluded as a whole.
Source labels, the two measured sample/line positions and scene order remain
separate. This does not fit or bind a replacement camera solution.
"""
import csv
import hashlib
import io
import math
from collections import Counter, defaultdict
from pathlib import Path
import tempfile

from . import camera_native, control_partition, joint_diagnostics
from .domain import ValidationError
from .production_inputs import check_source


def without_history(path, poll=lambda: None):
    """Conservative CDR equivalence: only the final ISIS history may vary."""
    def require(ok, reason):
        if not ok:
            raise ValidationError(reason)
    with path.open("rb") as file:
        entries=camera_native.parse_label(file)[0]
        tail=[e for e in entries if e["path"]==["HISTORY"]]
        fields={e["key"]:e["value"] for e in tail}
        require(len(fields)==len(tail) and fields.get("NAME")=="IsisCube","无法确认唯一 ISIS History")
        length=int(fields["STARTBYTE"])-1
        size=int(fields["BYTES"])
        require(length>0 and 0<size<1024**2 and path.stat().st_size==length+size,
                "History 不是独立尾部，不能认定两个 CUB 等价")
        tables=[e for e in entries if e["path"] in (["TABLE"],["ORIGINALLABEL"])]
        starts=[int(e["value"])-1 for e in tables if e["key"]=="STARTBYTE"]
        sizes=[int(e["value"]) for e in tables if e["key"]=="BYTES"]
        require(len(starts)==len(sizes)>=4 and all(0<a<a+n<=length for a,n in zip(starts,sizes))
                and max(a+n for a,n in zip(starts,sizes))==length,
                "相机表或源标签与历史边界不符")
        file.seek(0)
        sha=hashlib.sha256()
        while length:
            poll()
            block=file.read(min(length,4*1024**2))
            require(block,"相机文件提前结束")
            sha.update(block)
            length-=len(block)
        return sha.hexdigest()


def projector(origin):
    # Use the original fit-derived origin. Withheld samples may not move it.
    lon,lat=map(math.radians,(origin["lon"],origin["lat"]))
    r=origin["radius"]
    anchor=(0,0,r*math.cos(lat)*math.cos(lon),r*math.cos(lat)*math.sin(lon),r*math.sin(lat))
    info,project=joint_diagnostics.projection([anchor],origin["mode"])
    if any(not math.isclose(info[k],origin[k],abs_tol=1.e-9) for k in ("lon","lat","radius")):
        raise ValidationError("无法重建原相机解的平面检验投影")
    return project


class FitLocations:
    """Bounded lookup of nominal fit locations, including rejected measurements."""
    def __init__(self, distance):
        if not math.isfinite(distance) or distance <= 0:
            raise ValidationError("请指定正的拟合点隔离距离")
        self.distance=distance
        self.cells=defaultdict(list)
        self.size=0

    def index(self,xy):
        return tuple(math.floor(a/self.distance) for a in xy)

    def add(self,xy):
        self.cells[self.index(xy)].append(xy)
        self.size+=1

    def near(self,xy):
        i,j=self.index(xy)
        return any(math.dist(other,xy)<=self.distance
                   for x in range(i-1,i+2) for y in range(j-1,j+2)
                   for other in self.cells.get((x,y),()))

    def read(self,content,map_point):
        """Use training rays only, never a tune or final-check residual."""
        with io.TextIOWrapper(io.BytesIO(content),encoding="utf-8-sig",newline="") as file:
            for row in csv.DictReader(file):
                if row["purpose"]!="fit" or row["stage"]!="before":
                    continue
                if row["valid"]!="True":
                    raise ValidationError("原网络存在未定位的拟合量测，不能核实留出距离")
                xy=map_point(float(row["lon_deg"]),float(row["lat_deg"]))
                if not all(map(math.isfinite,xy)):
                    raise ValidationError("拟合位置超出检验投影范围")
                self.add(xy)
        if not self.size:
            raise ValidationError("缺少原版拟合位置，不能核实跨网取样距离")


def eligible(points,grids,training,pad_m):
    """Conservative track-wide exclusion using nominal coordinates only."""
    if not points or any(p is None for p in points):
        return "missing_nominal"
    for grid in grids:
        roles={control_partition.locate(grid,p,pad_m) for p in points}
        if "outside" in roles:
            return "outside"
        if "boundary" in roles:
            return "boundary"
        if roles!={"tune"}:
            return "other_group"
    if any(training.near(p) for p in points):
        return "near_fit"
    return "used"


def valid_ray(xy,ray,tolerance):
    return bool(ray and len(ray)==12 and all(map(math.isfinite,ray))
                and math.dist(xy,ray[:2])<=1.e-5 and 0<=ray[-1]<=tolerance
                and -360<=ray[9]<=360 and -90<=ray[10]<=90
                and .95*joint_diagnostics.RADIUS<math.hypot(*ray[2:5])<1.05*joint_diagnostics.RADIUS)


def correction(record,*,verify=False):
    if record.get("correction")=="embedded_jigsaw" and record.get("adjustment") is None and not record.get("adjust_path"):
        return None
    info=record.get("adjustment")
    shift=info.get("translation_m") if isinstance(info,dict) else None
    if (record.get("correction")!="asp_translation" or not record.get("prior_pointing") or
            record.get("updated_pointing")!=record["prior_pointing"] or
            not isinstance(shift,list) or len(shift)!=3 or
            not all(type(v) in (int,float) and math.isfinite(v) for v in shift)):
        raise ValidationError("请核对相机改正方式。内嵌姿态与外部月固平移不可叠加")
    if verify:
        from . import height_solution,production_cameras
        if not record.get("adjust_path"):
            raise ValidationError("月固平移文件缺失，请在原版本中核对相机")
        path=height_solution.verify_adjustment(Path(record["adjust_path"]),record)
        production_cameras.check(path,info)
    return shift


def reproject(runtime,tracks,originals,cameras,surface,tolerance,advance):
    """Run the two immutable camera states against each end's own measurement."""
    refs=defaultdict(list)
    for key,t in tracks.items():
        if t["purpose"]!="tune":
            raise ValidationError("此操作只允许调参轨迹，拟合与终检轨迹均不得参与")
        for i,xy in t["sl"].items():
            refs[i].append((key,xy))
    before,after={},{}
    for i,items in sorted(refs.items()):
        image,record=originals[i],cameras[i]
        advance(i,record,len(items))
        translation=correction(record,verify=True)
        nominal=check_source(image)
        corrected=check_source(record)
        if (camera_native.pointing_hash(nominal)!=record["prior_pointing"]
                or camera_native.pointing_hash(corrected)!=record["updated_pointing"]):
            raise ValidationError("姿态表与选取的原始、改正相机版本不一致")
        meta=camera_native.camera(image)
        if any(meta[k]!=record[k] for k in ("sensor","instrument","product_id","level")):
            raise ValidationError("原像与冻结相机不对应")
        shape=camera_native.surface(meta["shape"],runtime.config["data"])
        with tempfile.TemporaryDirectory(dir=runtime.work,prefix="replay-") as d:
            if shape["path"]!=surface["path"]:
                nominal=Path(d)/f"scene-{i}.cub"
                camera_native.private_copy(image,nominal,runtime.poll)
                runtime.change_surface(nominal,surface)
            for mode,path,out in (("before",nominal,before),("solved",corrected,after)):
                for j in range(0,len(items),12000):
                    selected=items[j:j+12000]
                    args={"translation":translation} if mode=="solved" and translation is not None else {}
                    rays=runtime.query(path,[p for _,p in selected],f"transfer-{i}-{mode}-{j}",read_only=True,**args)
                    for (key,p),r in zip(selected,rays,strict=True):
                        if valid_ray(p,r,tolerance):
                            out[key,i]=r
        check_source(image)
        check_source(record)
    return before,after


def assess(tracks,cameras,solution,before,after,grids,training,map_point,pad_m,*,include_raw=True):
    """Compare nominal, frozen planar baselines and the same physical cameras."""
    project=projector(solution["diagnostics"]["projection"])
    classify=joint_diagnostics.check_region(solution["region"])
    bench=solution["benchmark"]
    offsets={kind:{int(i):xy for b in bench for i,xy in b[kind]["offsets"].items()}
             for kind in ("shift","balanced")}
    def delta(a,b):
        return b[0]-a[0],b[1]-a[1]
    reasons=Counter()
    rows=[]
    for key,t in tracks.items():
        if t["purpose"]!="tune":
            raise ValidationError("禁止用终检或者拟合组比较相机版本")
        locations={i:map_point(*before[key,i][9:11]) if (key,i) in before else None for i in t["sl"]}
        reason=eligible(list(locations.values()),grids,training,pad_m)
        reasons[reason]+=1
        for a,b in t["edges"]:
            if cameras[a].get("group")!=cameras[b].get("group"):
                raise ValidationError("调参量测跨越独立分网，请分组复核")
            sensor=cameras[a]["sensor"] if cameras[a]["sensor"]==cameras[b]["sensor"] else "cross"
            row=dict(point=key,purpose="tune",a=a,b=b,sensor=sensor,zone="unknown",eligibility=reason)
            if not include_raw and reason != "used":
                rows.append(row)
                continue
            if (key,a) in before and (key,b) in before:
                raw=delta(project(before[key,a]),project(before[key,b]))
                row["before"]=raw
                for name,table in offsets.items():
                    ia,ib=cameras[a]["index"],cameras[b]["index"]
                    if ia in table and ib in table:
                        correction=delta(table[ia],table[ib])
                        row[name]=(raw[0]+correction[0],raw[1]+correction[1])
            if (key,a) in after and (key,b) in after:
                ra,rb=after[key,a],after[key,b]
                row["adjusted"]=delta(project(ra),project(rb))
                row["coords"]=[ra[9:11],rb[9:11]]
                zones={classify(ra),classify(rb)}
                row["zone"]=zones.pop() if len(zones)==1 else "boundary"
            rows.append(row)
    def summary(items):
        return joint_diagnostics.summarize(items,len(cameras))["tune"]
    eligible_rows=[r for r in rows if r["eligibility"]=="used"]
    partitions=defaultdict(list)
    for row in eligible_rows:
        partitions[cameras[row["a"]].get("group",0)].append(row)
    return dict(track_status=dict(reasons),train_measures=training.size,
                subnetworks=[dict(group=i+1,**joint_diagnostics._group(partitions[i]))
                             for i in range(len(bench))],
                fit_gap_m=training.distance,boundary_pad_m=pad_m,
                all_tune=summary(rows) if include_raw else None,screened=summary(eligible_rows),
                pairs=rows,scope="relative_tune_only")
