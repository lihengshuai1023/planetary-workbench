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

ALGORITHM=2
# Each bit is independent. Missing DEM support takes precedence over a generic
# missing ortho label, while quality risks may also affect valid pixels.
REASONS={
    "centre":(1,"中心无高程","核查 DEM、像对和直接落点"),
    "neighbour":(2,"地形邻域不全","补足外扩地形后重做正射"),
    "outside":(4,"超出地形范围","补齐边界地形"),
    "no_points":(8,"无直接落点且缺高程","检查共同纹理、交会角及视差"),
    "rejected":(16,"有落点但无高程","核查点云过滤与格网化参数"),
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
    "spot_failed":(1048576,"光斑未能取值","查看终检点对应 DEM 和邻域"),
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
        for dep in stage["dependencies"]:
            peer=book.steps.get(dep,{})
            if peer.get("kind")!="stereo":
                continue
            include(book,dep,"direct_count")
            if "direct_count" not in extra:
                item=next(f for f in peer["files"] if f["role"]=="product")
                file=artifact(directory(directory(book.path,"results"),dep),item)
                cloud=dict(path=str(file),attrs=item["attrs"],sha256=item["sha256"])
    if layer["kind"] in ("ortho","mosaic","dom_fusion"):
        source=book
        if layer["kind"]=="dom_fusion":
            source=books.get(book.tid,book.snap["upstream"]["id"])
            parents.append(source)
            selected=book.snap["options"]["ortho_ids"]
            observations=[source.steps[k]["result"] for k in selected]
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
                flags=flags,targets=book.snap.get("targets",{}).get("settings",{})),parents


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

    def ensure_window(self,book,key,win,expected=None):
        """Recreate a released index only on its original product, grid and integer window."""
        token=fingerprint([book.tid,book.rid,book.version,key,win,ALGORITHM])
        if expected is not None and token!=expected:
            raise ValidationError("成果或诊断版本已变化，请从成果地图重新定位补选范围")
        with self.lock:
            if token in self.data:
                rec=self.data[token]
                self._verify(rec)
                self.data.move_to_end(token)
                return token
            req,parents=evidence(self.views.books,book,key)
            td=TemporaryDirectory(prefix="lunar-diagnosis-")
            try:
                work=dict(path=td.name,win=win)
                output=self.views.analysis.run(self.views.prefix(),dict(req,action="diagnose",work=work,bits=PRIMARY),seconds=480)
                files=[req["entry"],*req["context"].values(),*[e for e in
                       (req.get("terrain"),req.get("cloud")) if e]]
                rec=dict(dir=td,work=work,books=[book,*parents],files=files,layer=key,summary=output,
                         created=time.monotonic())
                self._verify(rec)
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
            req=dict(action="issue_page",work=rec["work"],entry=book.entry(key),page=page,point=p,gap_id=gap_id,review=review)
            response=self.views.analysis.run(self.views.prefix(),req)
            return dict(response,token=token,summary=rec["summary"],window=rec["work"]["win"],
                        reasons={k:dict(bit=v,title=t,advice=a) for k,(v,t,a) in REASONS.items()})

