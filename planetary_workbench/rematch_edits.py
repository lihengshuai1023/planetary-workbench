"""Bind a local stereo retry to both the edited DEM and its actual pair evidence."""
import math
from pathlib import Path

from .domain import ValidationError
from .production_inputs import check_source
from .production_rework import _source, grow, settings

EDITABLE=("product","fill","source")
EVIDENCE=("grids","camera_solution","geometry","groups","images","region","reference","targets",
          "cell_pixels","source_grids","additional_parents","upstream","weight_source")


def _same_context(child,parent):
    def options(s):
        return {k:v for k,v in s["options"].items() if k not in ("rematch","rework")}
    if (any(child.get(k)!=parent.get(k) for k in EVIDENCE) or options(child)!=options(parent)
            or parent["options"]["mode"]!="terrain_fusion"):
        raise ValidationError("局部修改链中原片、相机、研究区、上游量测或融合参数有变化，请先核对版本")
    # An edit never re-runs stereo. Check the actual fusion algorithms, not
    # the release number or the optional tools used only for the prior retry.
    extras=("production_rework.py","rework_raster.py","terrain_review.py")
    algorithms={k:v for k,v in child["algorithm"].items() if k not in extras}
    if not algorithms or any(parent["algorithm"].get(k)!=v for k,v in algorithms.items()):
        raise ValidationError("局部修改与原融合版算法不同，请返回保留量测的版本重建对照")


def _unchanged(child,parent):
    def immutable(link):
        return {f["role"]:f["sha256"] for f in link["files"]
                if f["role"] not in (*EDITABLE,"tile_audit")}
    if immutable(child)!=immutable(parent):
        raise ValidationError("编辑前后纯立体或质检依据不一致，不能混用两个版本")


def _entry(op,change,link,report):
    audit=report["result"].get("rework",{})
    layers=audit.get("changed_layers",{})
    if (op["window"]!=change["window"] or op["action"]!=change["action"]
            or not audit.get("blocks") or audit["blocks"]!=audit.get("verified")
            or set(layers)-set(EDITABLE)
            or any(type(n) is not int or n<0 for n in layers.values())):
        raise ValidationError("旧修改缺少完整的分块核验，不能自动继承，请回查原修改版本")
    return dict(id=link["id"],hash=link["hash"],expected=layers,
                **{k:v for k,v in op.items() if k not in ("id","hash")})


def collect(root,tid,op):
    """Walk to the nearest run that retains the pair rasters. Keep no links
    to mutable user selections. Validate every saved parent before traversal.
    """
    from .production_refresh import _run
    from .production_rematch import _records
    snap,report,current=_source(root,tid,op)
    top=current
    chain=[]
    seen=set()
    while "rework" in snap:
        if current["id"] in seen:
            raise ValidationError("局部修改链出现循环，已停止重匹配")
        seen.add(current["id"])
        change=snap["rework"]
        edit=settings(snap["options"]["rework"],snap["options"]["mode"])
        before,previous,parent=_source(root,tid,edit)
        if parent!=change["source"]:
            raise ValidationError("局部修改所用的父版或文件登记已变化")
        _same_context(snap,before)
        _unchanged(current,parent)
        chain.append((_entry(edit,change,current,report),parent))
        snap,report,current=before,previous,parent
    path,state,original=_run(root,tid,current)
    if original!=snap:
        raise ValidationError("原量测记录在复核中发生变化")
    _,base=_records(path,state,original,op)
    if base["reports"]["merged"]!=current["reports"]["merged"]:
        raise ValidationError("原融合步骤登记与逐对量测不能相互核对")
    # Existing edit maps belong to the last rematch. Ordinary rework copies
    # these two historical layers unchanged just like other evidence layers.
    archive=snap.get("rematch",{}).get("source",{}).get("edits",{})
    prior=archive.get("records",[])
    outcome=report["result"].get("rematch_edits",{})
    roles={f["role"] for f in current["files"]}
    if prior:
        if (outcome.get("version")!=1 or archive.get("version")!=1
                or [r["id"] for r in outcome["rows"]]!=[r["id"] for r in prior]
                or not {"edit_index","edit_review"}<=roles):
            raise ValidationError("上次重匹配的编辑序号或复核图不完整，不能自动继承")
    elif roles.intersection(("edit_index","edit_review")):
        raise ValidationError("上次重匹配缺少对应的修改记录")
    files=[f for f in base["files"] if f["step"]!="merged"]
    files.extend(f for f in top["files"] if Path(f["path"]).suffix==".tif")
    # Re-verify the archived joined table, but never pass it to the edit
    # compositor as a raster or copy it over the newly fused point evidence.
    files.extend(dict(f,step="joint-provenance") for f in top["files"] if f["role"]=="joint_points")
    records=list(prior)
    for row,parent in reversed(chain):
        key="before-"+str(len(records)+1)
        parents=[dict(f,step=key) for f in parent["files"] if f["role"] in EDITABLE]
        if len(parents)!=len(EDITABLE):
            raise ValidationError("旧修改缺少高程、补缺或来源层，请检查版本记录")
        files.extend(parents)
        records.append(row)
    if not records or len({r["id"] for r in records})!=len(records):
        raise ValidationError("修改记录重复或缺失，不能确定复核顺序")
    edits=dict(version=1,records=records,inherited=len(prior),prior=[
        {k:r[k] for k in ("kept","pending")} for r in outcome.get("rows",[])])
    measurements={k:base[k] for k in ("id","hash","revision","reports")}
    result=dict(top,files=files,edits=edits,measurements=measurements)
    if "target" in base:
        result["target"]=base["target"]
    return snap,result


def configure(plan,opts):
    change=plan["rematch"]
    edits=change["source"].get("edits")
    if not edits:
        return ()
    grid=plan["grids"]["output"]
    x,y,w,h=change["core"]
    preview=[]
    for r in edits["records"]:
        a,b,c,d=r["window"]
        if a+c>grid["width"] or b+d>grid["height"]:
            raise ValidationError("历史修改超出当前格网")
        # Support outside a drawn window can affect a plane fit or a
        # conflict nomination. Global co-registration is checked afterwards.
        halo=max(2,opts["edge_pixels"])
        if r["action"]=="interpolate":
            halo=max(halo,math.ceil(r["diameter_m"]/grid["resolution_m"])+3)
        l,t,p,q=grow(grid,r["window"],halo)
        preview.append(dict(halo=halo,overlap=x<l+p and y<t+q and x+w>l and y+h>t))
    change["edit_preview"]=preview
    # In addition to the edit index and decisions, stage three 32-bit output layers.
    plan["estimate"]+=grid["width"]*grid["height"]*24
    plan["warnings"].append("已追溯到保留逐对量测的版本。只沿用依据和邻域未变且仍通过核验的修改。"
                            "发生变化时优先使用新立体量测，无立体高程的待核格保留空白。"
                            "全区配准可能波及框外，请检查完成后的复核清单。")
    return ("rematch_edits.py","rematch_protect.py","rework_raster.py","terrain_review.py")


def request(change,req):
    link=change["source"]
    edits=link["edits"]
    group=req["groups"][change["group"]]
    def paths(step):
        return {f["role"]:str(check_source(f)) for f in link["files"] if f["step"]==step}
    # The free-text review reason is local to the user's production record.
    return dict(inherited=edits["inherited"],prior=edits["prior"],
                records=[{k:v for k,v in row.items() if k!="reason"}|dict(halo=pre["halo"])
                         for row,pre in zip(edits["records"],change["edit_preview"],strict=True)],
                before=[paths("before-"+str(i+1)) for i in range(edits["inherited"],len(edits["records"]))],
                pair_before=paths("review-"+group["id"]),pair_after=group["files"])
