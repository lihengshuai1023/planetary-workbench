"""Provide frozen evidence for QA. Index temporary masks outside production."""
from collections import OrderedDict
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
import time

from .auditstate import fingerprint
from .domain import ValidationError
from .production import artifact,directory

# Version 3 distinguishes a masked count from zero and honours disjoint-pair
# support. Reconstruct v2 only for an exact saved repair window/token.
ALGORITHM=3
# Sample indexes used to lose failed spots when no alert threshold was set.
# Invalidate only these indexes. DEM and image repair windows retain their tokens.
HEIGHT_CHECK_ALGORITHM=4
# Opening the results panel must never start a cloud scan or a large-area pass.
AUTO_CELLS=1024**2
AUTO_BYTES=96*1024**2


def _small_request(req):
    if req.get("cloud"):
        return False
    entries=[req["entry"],*req["context"].values()]
    terrain=req.get("terrain")
    if terrain:
        entries.append(terrain)
        if (terrain["grid"]["width"]*terrain["grid"]["height"]>AUTO_CELLS
                or req["entry"]["grid"]["resolution_m"]>8*terrain["grid"]["resolution_m"]):
            return False
    return (sum(e["layer"]["size"] for e in entries)<=AUTO_BYTES and
            sum(e["grid"]["width"]*e["grid"]["height"] for e in entries)<=16*AUTO_CELLS)

# Each bit is independent. Missing DEM support takes precedence over a generic
# missing ortho label, while quality risks may also affect valid pixels.
REASONS={
    "centre":(1,"中心无高程","核查 DEM、像对和直接落点"),
    "neighbour":(2,"地形邻域不全","补足外扩地形后重做正射"),
    "outside":(4,"超出地形范围","补齐边界地形"),
    "no_points":(8,"无直接落点且缺高程","核对共同纹理、视差、交会角及实际落点范围"),
    "rejected":(16,"有落点但无高程","先核查原始落点、交会误差和格网化邻域。现有记录无法单独确定缺测原因"),
    "conflict":(32,"重叠高差冲突","复查相机版本、配准和备用对"),
    "screened":(64,"有候选但筛选未通过","查看逐对质检与模型假设"),
    "display":(128,"有原值但未用于显示","查看遮挡、接缝和回退选项"),
    "unknown":(256,"缺测原因待核验","检查上游原像、投影、控制和匹配记录"),
    "spike":(512,"相邻高差异常","对比原像、点云及参考地形，不自动剔除"),
    "indirect":(1024,"有高程但无直接落点","检查格网化邻域与真实落点"),
    "fill":(2048,"涉及补缺","核对补缺来源，必要时补测"),
    "registration":(4096,"配准或接缝风险","对比同一区域原像，调整接缝或返回控制网"),
    "support":(8192,"地形或通视风险","检查相机视线、支撑和遮挡"),
    "unverified":(16384,"局部证据不足","查看来源和未检区域"),
    "over":(32768,"检验高差超限","查看分组和逐点表，返工后另留独立样本"),
    "seam":(65536,"换源处亮度突变","对比换源两端，复核接缝与局部纹理"),
    "weak":(131072,"立体支撑薄弱","补选独立观测或备用像对"),
    "untested":(524288,"无检验样本","仅报告未检范围，不能据此判断缺高程"),
    "spot_failed":(1048576,"光斑未能取值","查看逐点高差表，核对研究区边界、格心和 DEM 取样邻域"),
    "inconsistent":(262144,"地形支撑与实际投影矛盾","核对地形版本和插值方法"),
}
PRIMARY={k:bit for k,(bit,_,__) in REASONS.items()}


def evidence(books,book,key):
    layer=book.layer(key)
    if layer["role"]!="product" or layer["kind"] not in {
            "dem","ortho","mosaic","terrain_pair","dom_fusion","geometry","height_check","reference"}:
        raise ValidationError("请从主产品图层进行诊断")
    step=layer["step"]
    record=book.steps[step]
    extra={}
    cloud=None
    terrain=None
    flags={}
    parents=[]
    def include(target,by_step,role,alias=None):
        k=by_step+"/"+role
        if k in target.layers:
            extra[alias or role]=target.entry(k)
    for role in ("candidates","support","quality","source","fill","count","risk","risks","above",
                 "accepted","points","possible","valid_pairs","disjoint","observations","angle","eligible",
                 "difference","decision","seam_code","seam_shift"):
        include(book,step,role)
    rr=record["result"]
    support=rr.get("terrain_support") or {}
    kernel=support.get("kernel") if support.get("verified") else None
    flags=next((rr[k]["flags"] for k in ("fusion","screening","display") if k in rr),{})
    if layer["kind"]=="dem":
        stage=next(s for s in book.snap["steps"] if s["id"]==step)
        stereo=[sid for sid in stage["dependencies"] if book.steps.get(sid,{}).get("kind")=="stereo"]
        for dep in stereo:
            peer=book.steps[dep]
            include(book,dep,"direct_count")
            if len(stereo)==1 and "direct_count" in extra and not rr.get("fusion"):
                key_ray=dep+"/ray_error"
                if (key_ray in book.layers and book.layers[key_ray]["grid"]==layer["grid"]
                        and extra["direct_count"]["layer"]["grid"]==layer["grid"]):
                    include(book,dep,"ray_error")
            if "direct_count" not in extra:
                item=next(f for f in peer["files"] if f["role"]=="product")
                file=artifact(directory(directory(book.path,"results"),dep),item)
                cloud=dict(path=str(file),attrs=item["attrs"],sha256=item["sha256"])
    if layer["kind"] in ("ortho","mosaic","dom_fusion"):
        source=book
        if layer["kind"]=="dom_fusion":
            source=books.get(book.tid,book.snap["upstream"]["id"])
            parents.append(source)
            if book.snap.get("additional_parents"):
                from .dom_groups import origin
                by_run={book.snap["upstream"]["id"]:source}
                observations=[]
                for scene in book.snap["scenes"]:
                    link,local=origin(book.snap,scene)
                    if link["id"] not in by_run:
                        item=by_run[link["id"]]=books.get(book.tid,link["id"])
                        parents.append(item)
                    if by_run[link["id"]].state["hash"]!=link["hash"]:
                        raise ValidationError("原正射组已变化，请重新打开融合结果")
                    observations.append(by_run[link["id"]].steps[local]["result"])
            else:
                observations=[source.steps[k]["result"] for k in book.snap["options"]["ortho_ids"]]
            widths={(q.get("terrain_support") or {}).get("kernel")
                    if (q.get("terrain_support") or {}).get("verified") else None for q in observations}
            kernel=next(iter(widths)) if len(widths)==1 else None
        for k,a in source.layers.items():
            if a["role"]=="interpolation" or a["kind"]=="reference" and a["role"]=="product":
                terrain=source.entry(k,mask=True)
                break
        if source.snap["options"]["mode"]=="final_ortho":
            base=books.get(source.tid,source.snap["upstream"]["id"])
            parents.append(base)
            name=source.snap["options"]["surface"]
            terrain=base.entry("merged/"+name,mask=True)
    entry=book.entry(key,mask=True)
    return dict(entry=entry,context=extra,cloud=cloud,terrain=terrain,kernel=kernel,
                flags=flags,targets=(book.snap.get("targets") or {}).get("settings") or {}),parents


def scope(grid,bounds):
    if bounds is None:
        return [0,0,grid["width"],grid["height"]]
    if not isinstance(bounds,list) or len(bounds)!=4 or any(
        type(v) not in (float,int) or not -1.e7<=v<=1.e7 for v in bounds):
        raise ValidationError("请在图上框选有效范围")
    x0,_,_,y0=grid["extent"]
    res=grid["resolution_m"]
    left=max(0,math.floor((bounds[0]-x0)/res))
    top=max(0,math.floor((y0-bounds[3])/res))
    right=min(grid["width"],math.ceil((bounds[2]-x0)/res))
    bottom=min(grid["height"],math.ceil((y0-bounds[1])/res))
    if right<=left or bottom<=top:
        raise ValidationError("框选范围与图幅没有重叠")
    return [left,top,right-left,bottom-top]


class IssueStore:
    """At most three temporary indexes, never modifying source imagery."""
    def __init__(self,views):
        self.views=views
        self.data=OrderedDict()
        self.lock=threading.RLock()

    def close(self):
        with self.lock:
            for rec in self.data.values():
                rec["dir"].cleanup()
            self.data.clear()

    def _verify(self,rec):
        for b in rec["books"]:
            b.verify()
        for k in rec["files"]:
            from .archive_files import attrs
            file=Path(k["path"])
            if file.is_symlink() or not file.is_file() or attrs(file.stat())!=k["attrs"]:
                raise ValidationError("诊断依据已发生变化，请重新核对运行")

    def ensure(self,book,key,extent):
        win=scope(book.grids[book.layer(key)["grid"]],extent)
        return self.ensure_window(book,key,win)

    def overview(self,book,key):
        """Only full-area indexes are comparable to the frozen product's totals."""
        win=scope(book.grids[book.layer(key)["grid"]],None)
        if not self.lock.acquire(blocking=False):
            return None,"busy"
        try:
            token=self.ensure_window(book,key,win,automatic=True)
            if token is None:
                return None,"deferred"
            return self.data[token]["summary"],"spatial"
        finally:
            self.lock.release()

    def ensure_window(self,book,key,win,expected=None,*,automatic=False):
        """Recreate a released index only on its original product, grid and integer window."""
        identity=[book.tid,book.rid,book.version,key,win]
        sampled=book.layer(key)["kind"]=="height_check"
        legacy=not sampled and not automatic and expected is not None and expected==fingerprint([*identity,2])
        version=HEIGHT_CHECK_ALGORITHM if sampled else ALGORITHM
        token=fingerprint([*identity,2 if legacy else version])
        if expected is not None and token!=expected:
            raise ValidationError("成果或诊断版本已变化，请从成果地图重新定位补选范围")
        with self.lock:
            if token in self.data:
                rec=self.data[token]
                try:
                    self._verify(rec)
                except (OSError,ValidationError):
                    self.data.pop(token)["dir"].cleanup()
                    raise
                if not automatic:
                    rec["automatic"]=False
                self.data.move_to_end(token)
                return token
            # Background summaries must not evict a manual selection or hold up a
            # user looking at another product. An existing full index is free to use.
            release=next((k for k,v in self.data.items() if v.get("automatic")),None) if len(self.data)>=3 else None
            if automatic:
                if win[2]*win[3]>AUTO_CELLS or self.views.analysis.lock.locked():
                    return None
                if len(self.data)>=3 and release is None:
                    return None
            req,parents=evidence(self.views.books,book,key)
            if automatic and not _small_request(req):
                return None
            if legacy:
                req["restore_v2"]=True
            td=TemporaryDirectory(prefix="lunar-diagnosis-")
            try:
                work=dict(path=td.name,win=win)
                output=self.views.analysis.run(self.views.prefix(),dict(req,action="diagnose",work=work,bits=PRIMARY),
                                               seconds=10 if automatic else 480)
                files=[req["entry"],*req["context"].values(),*[e for e in
                       (req.get("terrain"),req.get("cloud")) if e]]
                rec=dict(dir=td,work=work,books=[book,*parents],files=files,layer=key,summary=output,
                         created=time.monotonic(),automatic=automatic)
                self._verify(rec)
                if release:
                    self.data.pop(release)["dir"].cleanup()
                self.data[token]=rec
                while len(self.data)>3:
                    self.data.popitem(last=False)[1]["dir"].cleanup()
                return token
            except BaseException:
                td.cleanup()
                raise

    def get(self,book,key,token):
        if not isinstance(token,str) or not re.fullmatch("[0-9a-f]{64}",token):
            raise ValidationError("无效的诊断版本")
        with self.lock:
            rec=self.data.get(token)
            if (not rec or rec["layer"]!=key or rec["books"][0].version!=book.version or
                    book.rid!=rec["books"][0].rid or book.tid!=rec["books"][0].tid):
                raise ValidationError("诊断缓存已过期，请重新分析缺口")
            self._verify(rec)
            self.data.move_to_end(token)
            return rec

    def page(self,book,key,token,data):
        from .result_view import number,point
        with self.lock:
            rec=self.get(book,key,token)
            p=point(data["point"]) if "point" in data else None
            page=number(data.get("page",0),0,1_000_000_000,True)
            gap_id=None
            if "gap_id" in data:
                if p is not None or "page" in data or rec["summary"]["clipped"]:
                    raise ValidationError("请在全区诊断中单独输入报告的缺口编号")
                gap_id=number(data["gap_id"],1,rec["summary"]["gap"]["count"],True)
            review=data.get("review")
            if "review" in data and (not isinstance(review,str) or review not in rec["summary"].get("review",{})
                                     or gap_id is not None or p is not None):
                raise ValidationError("请单独选择本次诊断已发现的复核类别")
            order=data.get("sort","area")
            if order not in ("area","gain","width"):
                raise ValidationError("请按面积、等效宽度或潜在修复收益排列")
            req=dict(action="issue_page",work=rec["work"],entry=book.entry(key),page=page,point=p,gap_id=gap_id,review=review,sort=order)
            response=self.views.analysis.run(self.views.prefix(),req)
            reasons={k:dict(bit=v,title=t,advice=a) for k,(v,t,a) in REASONS.items()}
            if req["entry"]["layer"]["kind"]=="height_check":
                reasons["unknown"].update(title="检验点数未知",
                    advice="请核对检验候选点数图或逐点高差表。缺少计数时，无法区分未抽样和取值失败。")
            return dict(response,token=token,summary=rec["summary"],window=rec["work"]["win"],reasons=reasons)

