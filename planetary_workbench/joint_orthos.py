"""Read the actual map measurements used in a frozen terrain-guided edge.

The two positions are independent observations, not positions derived by
projecting one point into both cameras. The map is the original proposal
grid, not a new orthorectification from the solution under review.
"""
import math

from .auditstate import fingerprint
from .control_ground import _bindings
from .domain import ValidationError
from .production import document
from .production_inputs import check_source


def _pair(value):
    return (isinstance(value,list) and len(value)==2 and
            all(type(v) in (float,int) and math.isfinite(v) for v in value))


def observation(net,track,edge,points):
    """Do not attach a proposal from another edge of a multi-view track."""
    schedule=net.get("schedule",{}).get("guided") or {}
    if not schedule.get("source") or track.get("origin")!=schedule["source"]:
        raise ValidationError("该点没有可追溯的构网正射记录，可核对两端原像")
    matches=[e for e in [track.get("evidence"),*track.get("edge_evidence",[])]
             if isinstance(e,dict) and e.get("scenes")==edge]
    if len(matches)!=1:
        raise ValidationError("没有这两景唯一的直接正射量测，请查看原像")
    ev=matches[0]
    if (not all(_pair(ev.get(k)) for k in ("a","b")) or
            not isinstance(ev.get("xy"),list) or len(ev["xy"])!=2 or not all(map(_pair,ev["xy"])) or
            not isinstance(ev.get("native"),list) or len(ev["native"])!=2):
        raise ValidationError("两端的原像与正射位置记录不完整，请查看原像")
    for i,raw in zip(edge,ev["native"],strict=True):
        m=points[i]
        if (not isinstance(raw,list) or not _pair(raw[:2]) or m.get("source")!="guided" or
                m.get("initial")!=raw[:2] or [m["sample"],m["line"]]!=raw[:2]):
            raise ValidationError("原像量测已编辑或来源有变，不能沿用原正射位置")
    return ev


def locations(ev,grid,shared,side):
    """Grid coordinates are zero-based pixel centres. No snapping of marks."""
    res=grid["resolution_m"]
    left,_,_,top=grid["extent"]
    pixels=[ev["a"],ev["b"]]
    for (x,y),(u,v) in zip(pixels,ev["xy"],strict=True):
        if (not 0<=x<=grid["width"]-1 or not 0<=y<=grid["height"]-1 or
                abs(left+(x+.5)*res-u)>1e-5 or abs(top-(y+.5)*res-v)>1e-5):
            raise ValidationError("正射量测与原格网位置不一致，请核对版本和像元中心")
    nearest=[[math.floor(v+.5) for v in p] for p in pixels]
    centers=nearest
    if shared:
        centers=[[math.floor((a+b)*.5+.5) for a,b in zip(*pixels)]]*2
        if any(abs(a-b)>side//2 for p in nearest for a,b in zip(p,centers[0])):
            raise ValidationError("两个量测点超出当前窗口，请增大窗口或选择“各自居中”")
    return centers,nearest


def _selection(source,edge):
    selected={k:source.get(k) for k in ("run","run_sha256","terrain","grid","previous","region_sha256")}
    for key in ("camera","ortho","sensors"):
        if key=="sensors" and key not in source:
            continue  # Earlier frozen plans recorded the sensors only in the production snapshot.
        values=source.get(key)
        if (not isinstance(values,list) or len(values)!=len(source["camera"]) or
                not all(0<=i<len(values) for i in edge)):
            raise ValidationError("原构网记录的景序或传感器信息不完整，请检查原正射运行")
        selected[key]=[values[i] for i in edge]
    return selected


def _verify(book,images,expected):
    book.verify()
    steps={v["step"] for v in expected["ortho"]}
    bindings=_bindings(book.path,book.state,book.snap,book.invalid,images,only=steps)
    # Pin the verified value on the first read so the post-read check covers it too.
    expected.setdefault("sensors",bindings["sensors"])
    if (len(steps)!=2 or expected!=bindings or
            any(img.get("sha256")!=cam["sha256"] for img,cam in zip(images,expected["camera"],strict=True))):
        raise ValidationError("相机、正射、地形或研究区与构网记录不符，请回到原版成果核对")
    for img in images:
        check_source(img)


def windows(service,run,state,net,edge,ev,space,side):
    plan=document(run/"plan.json")
    source=plan.get("guided")
    schedule=net["schedule"]["guided"]
    if (not source or plan.get("id")!=run.name or plan.get("task_id")!=net["task_id"] or
            fingerprint(plan)!=state.get("plan_sha256") or schedule["source"]!=source["run_sha256"] or
            schedule["run"]!=source["run"] or source["terrain"]["sha256"]!=schedule["terrain"] or
            any(schedule["ortho"][i]!=source["ortho"][i]["sha256"] for i in edge)):
        raise ValidationError("构网正射运行或摘要已变化，请核对原控制网版本")
    return map_frames(service,net["task_id"],net["images"],edge,ev,space,side,source)


def map_frames(service,task,all_images,edge,ev,space,side,source):
    expected=_selection(source,edge)
    images=[all_images[i] for i in edge]
    book=service.results.books.get(task,source["run"])
    _verify(book,images,expected)
    grid=expected["grid"]
    centers,nearest=locations(ev,grid,space=="ground",side)
    inputs=[]
    for j,ref in enumerate(expected["ortho"]):
        entry=book.entry(ref["step"]+"/product",mask=True)
        layer=entry["layer"]
        if (layer["grid"]!="output" or layer["kind"]!="ortho" or layer["sha256"]!=ref["sha256"]
                or entry["path"]!=ref["path"] or entry["attrs"]!=ref["attrs"]):
            raise ValidationError("正射图与原构网来源不符，请检查该次运行")
        inputs.append(dict(entry=entry,center=centers[j],pixel=nearest[j]))
    req=dict(action="ground_pair",sources=inputs,side=side)
    patches=service.results.reader.run(service.results.prefix(),req)
    _verify(book,images,expected)
    frames=[]
    for i,pos,src,patch in zip(edge,(ev["a"],ev["b"]),inputs,patches,strict=True):
        layer=src["entry"]["layer"]
        frames.append(dict(index=i,x=pos[0],y=pos[1],patch=patch,sensor=layer["sensor"],
                           unit=layer["unit"],sha256=layer["sha256"]))
    return dict(frames=frames,ground=dict(run=source["run"],run_sha256=source["run_sha256"],
                resolution_m=grid["resolution_m"],xy=ev["xy"],method=ev["method"]))
