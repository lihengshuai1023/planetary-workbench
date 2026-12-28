"""Schedule complete backup branches using actual DEM gaps and frozen camera samples."""
import base64
from pathlib import Path
import tempfile

from .domain import ValidationError


def _encode(data):
    return base64.b64encode(data.tobytes()).decode("ascii")


def _decode(text,dtype,n):
    import numpy as np
    values=np.frombuffer(base64.b64decode(text,validate=True),dtype)
    if values.size!=n:
        raise ValidationError("相机复核样本数量不一致，请重新复核")
    return values


def freeze(report,cells,xyz,images,records,poll):
    """Reuse already projected sight lines. Never reopen a source image here."""
    import numpy as np
    from .pair_geometry import pair
    grid=cells.grid
    index={im["scene"]:im for im in images}
    support={}
    for p in report["details"][len(report["groups"]):]:
        poll()
        summary,_,flags=pair(cells,xyz,[index[k] for k in p["scenes"]],records,report["options"])
        if summary["key"]!=p["key"] or summary["expected"]!=p["expected"]:
            raise ValidationError("备用对复核范围已变化，请重新选择")
        support[p["key"]]=_encode(np.packbits(flags["expected"],bitorder="little"))
    return dict(schema=1,proj=grid.proj,width=grid.w,left=grid.extent[0],top=grid.extent[3],scale=grid.scale,
                at=_encode(grid.indices[cells.near].astype("<u4")),weight=_encode(cells.weight.astype("<u4")),
                samples=len(cells.weight),expected=support)


def locations(evidence,grid):
    import numpy as np
    from pyproj import Transformer
    if not evidence:
        return np.empty((0,2),dtype=np.int32)
    at=_decode(evidence["at"],"<u4",evidence["samples"])
    r,c=divmod(at,evidence["width"])
    east=evidence["left"]+(c+.5)*evidence["scale"]
    north=evidence["top"]-(r+.5)*evidence["scale"]
    x,y=Transformer.from_crs(evidence["proj"],grid["proj"],always_xy=True).transform(east,north)
    ij=np.column_stack([(x-grid["extent"][0])/grid["resolution_m"],(grid["extent"][3]-y)/grid["resolution_m"]])
    ij[~np.isfinite(ij)]=-1
    return np.floor(ij).clip(-1,max(grid["width"],grid["height"])).astype(np.int32)


def _observe(ctx,entries,evidence):
    from .auditstate import atomic_json
    from .production import artifact,document
    from .dependencies import child_environment
    import numpy as np
    grid=ctx.plan["grids"].get("dem") or ctx.plan["grids"]["output"]
    lookup={}
    def source(step,role):
        file=next((v for v in step["files"] if v["role"]==role),None)
        if not file:
            return None
        folder=ctx.run/"results"/step["id"]
        path=artifact(folder,file)
        lookup[path]=file
        return str(path)
    files=[dict(product=source(dem,"product"),count=source(stereo,"direct_count")) for dem,stereo in entries]
    if any(not f["product"] for f in files):
        raise ValidationError("缺少已核验的 DEM 文件")
    ctx.verify_environment()
    with tempfile.TemporaryDirectory(dir=ctx.run,prefix="support-") as wd:
        folder=Path(wd)
        atomic_json(folder/"request.json",dict(grid=grid,files=files))
        np.save(folder/"points.npy",locations(evidence,grid),allow_pickle=False)
        prefix=ctx.env["prefix"]
        env=child_environment(prefix)
        env.update(PROJ_NETWORK="OFF",OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",TMPDIR=wd)
        # Use the production cancellation loop without routing a local audit to a remote node.
        ctx.work=folder
        ctx.step={"label":"按实测 DEM 缺口核对备用像对"}
        ctx.commands=[]
        ctx.invoke("python",[str(Path(prefix)/"bin/python"),"-I","-B",
                   str(Path(__file__).with_name("pair_support_raster.py"))],folder,env)
        stats=document(folder/"support.json")
        codes=np.load(folder/"codes.npy",allow_pickle=False)
    for path,file in lookup.items():
        artifact(path.parent,file)
    return stats,codes


def evaluate(report,options,candidates,completed,observe,siblings=()):
    """No support claims from percentages. Use raster union only for spatial thresholds."""
    import numpy as np
    from .production_pairs import trigger
    limits=options.get("backup_limits",{})
    quality={k:v for k,v in limits.items() if k in ("max_p95_m","max_lr_px")}
    primary=candidates[0]["backup_for"]
    evidence=report.get("spatial_support")
    # Only observations that passed the requested matching quality tests may
    # satisfy a spatial threshold. No averaging away poor ray/LR diagnostics.
    family=[primary]+[key for key in siblings if "dem-"+key in completed]
    accepted=[]
    for k in family:
        if ("dem-"+k in completed and "stereo-"+k in completed and not
                trigger(dict(backup_for=k,backup_below=0),completed,quality)):
            accepted.append((completed["dem-"+k],completed["stereo-"+k]))
    stats,codes=None,None
    if accepted and (evidence or len(family)>1):
        stats,codes=observe(accepted,evidence)
    if evidence:
        n=evidence["samples"]
        weights=_decode(evidence["weight"],"<u4",n)
        total_weight=int(weights.sum())
        if not total_weight:
            raise ValidationError("相机复核样本权重无效，请重新复核")
        if not accepted:
            codes=np.ones(n,dtype="u1")
    order=[]
    for p in candidates:
        reason=trigger(p,completed,limits)
        info={"decision":"run" if reason else "standby"}
        if stats and reason:
            area=stats["area_pixels"]
            valid=stats["valid_pixels"]
            direct=stats["direct_pixels"]
            info.update(area=area,available=valid,largest_gap_m2=stats["largest_gap_m2"],
                        direct=direct,included=len(accepted))
            if len(family)>1:
                enough=(100*valid>=p["backup_below"]*area and
                        ("max_gap_m2" not in limits or stats["largest_gap_m2"]<=limits["max_gap_m2"]) and
                        ("min_direct" not in limits or direct is not None and 100*direct>=area*limits["min_direct"]))
                # If the only original trigger is failure, a coarse partial
                # replacement does not prove that all useful gaps are closed.
                specified=bool(p["backup_below"] or limits)
                if enough and (specified or valid==area):
                    info.update(decision="standby",satisfied=True)
                    reason=""
        gain=largest_gain=0
        if evidence and codes is not None and reason:
            key=report["details"][p["number"]-1]["key"]
            predicted=np.unpackbits(_decode(evidence["expected"][key],"u1",(n+7)//8),bitorder="little")[:n].astype(bool)
            # A DEM cell may be supported only by its neighbours. Conversely,
            # a measured point can be rejected by point2dem. These are two
            # different targets, evaluated against the *current* accepted union.
            gap=stats and stats["largest_gap_m2"]>limits.get("max_gap_m2",float("inf"))
            coverage=stats and 100*stats["valid_pixels"]<p["backup_below"]*stats["area_pixels"]
            direct=stats and limits.get("min_direct",0)>0
            unknown=bool(direct and stats["direct_pixels"] is None)
            need_direct=direct and not unknown and 100*stats["direct_pixels"]<limits["min_direct"]*stats["area_pixels"]
            missing=np.zeros(n,dtype=bool)
            basis=[]
            if not accepted or gap or coverage or not (need_direct or unknown):
                missing=(codes&3)==1
                basis.append("dem")
            if need_direct:
                missing|=(codes!=0)&((codes&4)==0)
                basis.append("direct")
            if gap:
                # Never claim that covering a sparse sample actually splits a
                # component. Its size is remeasured after the branch publishes.
                largest=(codes&8)!=0
                largest_gain=int(weights[largest&predicted].sum())
                info.update(largest_samples=int(largest.sum()),largest_gain=100*largest_gain/total_weight)
            if basis and codes.any():
                gain=int(weights[missing&predicted].sum())
                info.update(estimated_gain=100*gain/total_weight,sampled_gap=100*int(weights[missing].sum())/total_weight)
            info.update(samples=int(np.count_nonzero(codes)),baseline_empty=not accepted,
                        basis=basis,direct_unknown=unknown)
        order.append(((not bool(reason),-largest_gain,-gain,p["number"]),p,reason,info))
    return sorted(order,key=lambda v:v[0])


def scheduled(ctx,completed,retry):
    """Only reorder whole, not-yet-started branches. Publication remains in snapshot order."""
    from .production_pairs import trigger
    steps=ctx.plan["steps"]
    if "trial" in ctx.opts:
        yield from steps
        return
    families={}
    for step in steps:
        p=step.get("pair",{})
        if p.get("backup_for"):
            families.setdefault(p["backup_for"],{}).setdefault(p["id"],[]).append(step)
        else:
            yield step
    report=ctx.plan.get("camera_review") or {}
    decisions=ctx.state.setdefault("backup_spatial",{})
    for primary,items in families.items():
        pending=[]
        for key,branch in items.items():
            # Recheck the remaining siblings against completed DEMs even on
            # a targeted retry. The caller alone may dispatch the named pair.
            if key==retry or "stereo-"+key in completed:
                yield from branch
            else:
                pending.append(branch[0]["pair"])
        while pending:
            ctx.poll(True)
            if not any(trigger(p,completed,ctx.opts.get("backup_limits",{})) for p in pending):
                for p in pending:
                    yield from items[p["id"]]
                break
            if "grids" not in ctx.plan or len(items)==1 and not report.get("spatial_support"):
                yield from items[pending.pop(0)["id"]]
                continue
            ranking=evaluate(report,ctx.opts,pending,completed,
                             lambda entries,data:_observe(ctx,entries,data),items)
            _,first,_,info=ranking[0]
            # A failed or interrupted branch never lends estimated coverage to
            # the next one. Refresh the measured union after each publication.
            pending.remove(first)
            decisions[first["id"]]=info
            yield from items[first["id"]]
            if info["decision"]=="standby":
                for _,p,_,other in ranking[1:]:
                    decisions[p["id"]]=other
                    yield from items[p["id"]]
                break
