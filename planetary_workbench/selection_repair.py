"""Plan extra observations for a frozen product window, never change the task AOI."""
import base64
import re
import zlib

from .domain import ValidationError
from . import coverage_grid as cg
from .stereo_pairs import identity
from .result_issues import REASONS


# Only flags derived from production are eligible. No final check observations
# (or their gaps) may be used as a target for optimizing the next solution.
RISKS={"weak","conflict","fill","spike","indirect","support","seam","registration",
       "no_points","rejected","screened","display","centre","neighbour","outside","unknown","inconsistent"}
CONFLICTS={"cross":"跨传感器高差冲突","nac":"NAC 内部冲突","shadowcam":"ShadowCam 内部冲突"}


class Population:
    """Original diagnostic pixel counts per equal-area cell as binary planes.

    A coarser footprint may contain many target pixels. Count each once,
    even when covered by several selected pairs or reverse samples.
    """
    def __init__(self,payload,grid,total):
        import numpy as np
        count=grid.w*grid.h
        raw=zlib.decompress(base64.b64decode(payload,validate=True))
        if len(raw)!=4*count:
            raise ValidationError("补选格网与原像元计数不一致，请重新定位")
        bins=np.frombuffer(raw,dtype="<u4")
        if int(bins.sum())>total:
            raise ValidationError("补选像元统计超出原图选区，请重新定位")
        self.planes=[]
        for i in range(int(bins.max()).bit_length()):
            bits=cg.pack((bins&(1<<i))!=0)&grid.inside
            if bits:
                self.planes.append((1<<i,bits))
        self.total=total
        self.mapped=self(grid.inside)

    def __call__(self,bits):
        return sum(weight*(bits&mask).bit_count() for weight,mask in self.planes)

    def forecast(self,result,unknown,inside):
        complete=result["layers"][-1]
        pending=inside&~complete
        possible=result["reachable"]
        local=self(result["selected_local"])
        expected=self(complete)
        return dict(total=self.total,covered=expected,local=local,added=expected-local,
                    recoverable=self(pending&possible),unknown=self(pending&unknown&~possible),
                    insufficient=self(pending&~(possible|unknown)),unmapped=self.total-self.mapped,
                    enumerated=result.get("enumerated",0))


def _window(w):
    return (isinstance(w,list) and len(w)==4 and all(type(i) is int and i>=0 for i in w)
            and min(w[2:])>0)


def _hex(value,n=64):
    return isinstance(value,str) and len(value)==n and re.fullmatch("[0-9a-f]+",value)


def settings(p):
    required={"run","step","hash","window","voids","avoid"}
    if (not isinstance(p,dict) or set(p)-{"diagnosis"}!=required
            or not _hex(p["run"],32) or not _hex(p["hash"])
            or not isinstance(p["step"],str) or not re.fullmatch("[A-Za-z0-9_-]{1,120}",p["step"])
            or type(p["voids"]) is not bool or type(p["avoid"]) is not bool or not _window(p["window"])):
        raise ValidationError("请从历史成果地图重新选择补测范围")
    if "diagnosis" in p:
        d=p["diagnosis"]
        if (p["voids"] or not isinstance(d,dict)
                or set(d) not in ({"token","window","gap"},{"token","window","reason"},{"token","window","gap","terrain"})
                or "terrain" in d and d["terrain"] is not True
                or not _hex(d["token"]) or not _window(d["window"])
                or ("gap" in d and (type(d["gap"]) is not int or d["gap"]<1))
                or ("reason" in d and (not isinstance(d["reason"],str)
                                       or d["reason"] not in RISKS|CONFLICTS.keys()))):
            raise ValidationError("请从成果地图选择一个缺口或生产质量风险")
        x,y,w,h=p["window"]
        l,t,a,b=d["window"]
        if x<l or y<t or x+w>l+a or y+h>t+b:
            raise ValidationError("补选范围超出原诊断窗口")


def source(service,tid,region,p,*,verify=True):
    settings(p)
    book=service.results.books.get(tid,p["run"])
    if book.state["hash"]!=p["hash"] or cg.key(book.snap.get("region"))!=cg.key(region):
        raise ValidationError("补测成果与当前检索的研究区或版本不一致，请按原研究区检索")
    step=p["step"]
    key=step+"/product"
    layer=book.layer(key)
    if layer["kind"]=="height_check":
        raise ValidationError("未检区不是地形缺测，请从实际 DEM 或正射成果补选")
    if p["voids"] and layer["kind"]=="dem" and step+"/stereo" in book.layers:
        key=step+"/stereo"   # Explicitly include holes hidden by a reference/interpolation.
    elif p["voids"] and layer["kind"]=="dom_fusion" and step+"/eligible" in book.layers:
        key=step+"/eligible" # A display fallback is not a reliable source.
    entry=book.entry(key,mask=True)
    x,y,w,h=p["window"]
    if x+w>entry["grid"]["width"] or y+h>entry["grid"]["height"]:
        raise ValidationError("所选范围超出原图，请重新框选")
    if d:=p.get("diagnosis"):
        l,t,a,b=d["window"]
        if l+a>entry["grid"]["width"] or t+b>entry["grid"]["height"]:
            raise ValidationError("原诊断窗口已发生变化，请重新定位")
        if verify:
            _diagnosis(service.results.issues,book,p)
    return book,entry


def _diagnosis(store,book,p):
    """Resolve only server-owned masks. Component IDs are local to the original window."""
    d=p["diagnosis"]
    layer=p["step"]+"/product"
    with store.lock:
        token=store.ensure_window(book,layer,d["window"],d["token"])
        rec=store.get(book,layer,token)
        data=dict(work=rec["work"])
        if "gap" in d:
            if d["gap"]>rec["summary"]["gap"]["count"]:
                raise ValidationError("所选缺口不在原诊断中，请重新定位")
            if d.get("terrain"):
                if book.layer(layer)["kind"] not in ("ortho","mosaic","dom_fusion"):
                    raise ValidationError("正射地形阻塞只能从对应的影像成果中选择")
                data["require"]=sum(REASONS[k][0] for k in ("centre","neighbour","outside"))
                return dict(data,gap=d["gap"]),f"缺口 #{d['gap']} 的地形阻塞位置"
            return dict(data,gap=d["gap"]),f"缺口 #{d['gap']}"
        reason=d["reason"]
        if reason in CONFLICTS:
            role=p["step"]+"/risks"
            mask=book.steps[p["step"]]["result"].get("fusion",{}).get("flags",{}).get(reason+"_conflict")
            if not mask or role not in book.layers:
                raise ValidationError("该版没有分源冲突证据，请重新选择风险类别")
            return dict(data,bit=mask,risk=book.entry(role)),CONFLICTS[reason]
        bit,title,_=REASONS[reason]
        return dict(data,bit=bit),title


def attempted(snap,step,mode):
    """Skip already tested combinations, keeping each partner for a new pair."""
    stage=next(q for q in snap["steps"] if q["id"]==step)
    inputs=snap.get("images",[])
    def names(images):
        return [identity(im.get("product_id") or im.get("product") or "") for im in images]
    # Per-pair products in a batch carry pair.indices. A local rematch
    # carries scene_indices alongside *all* its parent's fusion groups.
    # Listing all inputs would hide untried reserves or unrelated partners.
    groups=snap.get("groups") or []
    indices=(stage.get("pair") or {}).get("indices") or stage.get("scene_indices")
    if not indices and stage["kind"]=="terrain_pair":
        indices=groups[stage["group"]]["indices"]
    if mode=="single":
        if indices:
            rows=[inputs[i] for i in indices]
        elif stage["kind"] in ("ortho","geometry") and stage.get("index") is not None:
            rows=[inputs[stage["index"]]]
        else:
            rows=snap.get("scenes") or inputs
        return {k for k in names(rows) if k}
    if indices:
        groups=[dict(indices=indices)]
    elif not groups and stage["kind"]=="dem" and len(inputs)==2:
        groups=[dict(indices=[0,1])]
    used=set()
    for group in groups:
        ids=names([inputs[i] for i in group.get("indices",[])])
        if len(ids)==2 and all(ids):
            used.add("+".join(sorted(ids)))
    return used


def apply(service,tid,region,grid,p,mode,progress):
    """Restrict recommendation scores only. The original lattice key and
    coordinate indices must remain identical to the stored evidence masks.
    """
    progress(stage="把成果窗口映射到本次有效区网格")
    book,entry=source(service,tid,region,p,verify=False)
    grid_info=dict(width=grid.w,height=grid.h,proj=grid.proj,extent=grid.extent,spacing=grid.scale)
    q=dict(action="transfer",entry=entry,destination=grid_info,window=p["window"],voids=p["voids"],population=True)
    label=None
    def transfer():
        return service.results.analysis.run(service.results.prefix(),q,seconds=240)
    if "diagnosis" in p:
        store=service.results.issues
        # Hold the LRU entry until the isolated reader releases its mappings.
        with store.lock:
            q["target"],label=_diagnosis(store,book,p)
            q["reasons"]={k:REASONS[k][0] for k in sorted(RISKS)}
            result=transfer()
            store.get(book,p["step"]+"/product",p["diagnosis"]["token"])
    else:
        result=transfer()
    book.verify()
    book.file(entry["layer"]["id"])
    if not result["pixels"]:
        raise ValidationError("所选范围内没有待补测像元，请切到整个框选范围，或调整选区")
    mapped=int.from_bytes(base64.b64decode(result["mapped"]),"little")
    centres=int.from_bytes(base64.b64decode(result["centres"]),"little")
    whole=grid.n
    grid.inside&=mapped|centres
    grid.n=grid.inside.bit_count()
    if not grid.n:
        raise ValidationError("待补测范围小于选片网格或贴近边界，无法可靠统计，请增大框选范围")
    previous=attempted(book.snap,p["step"],mode) if p["avoid"] else set()
    info=dict(original_pixels=result["pixels"],role=entry["layer"]["role"],cells=grid.n,
              by_centres=(grid.inside&centres).bit_count(),area_cells=whole,previous=sorted(previous),
              file_sha256=entry["layer"]["sha256"])
    if label:
        info["target"]=label
        if p["diagnosis"].get("terrain") or p["diagnosis"].get("reason") in ("centre","neighbour","outside"):
            info["terrain"]=True
        info["causes"]=[dict(key=k,title=REASONS[k][1],action=REASONS[k][2],pixels=n)
                        for k,n in sorted(result.get("causes",{}).items(),key=lambda pair:-pair[1])]
    population=Population(result["population"],grid,result["pixels"]) if "population" in result else None
    return info,previous,population

