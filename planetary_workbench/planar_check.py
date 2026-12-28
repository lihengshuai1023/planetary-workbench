"""Planar inspections are append-only. They never change a camera or a raster."""
from collections import Counter, defaultdict
from contextlib import contextmanager, closing
from datetime import datetime
import csv
from io import StringIO
import json
import math
import re
import sqlite3
from statistics import median

from . import control_reference as survey
from .auditstate import fingerprint
from .domain import ValidationError
from .production import locked
from .result_view import check_keys, number
from .store import now

SCHEMA = "lunar-planar/1"
LABELS = {"tune":"开发复核", "check":"外部终检", "relative":"两图相对配准", "dependent":"同源或模拟对照"}
STATUSES = {"ok":"有值","unmeasured":"未量测","off_image":"图幅外","outside":"研究区外",
            "void":"成果缺测","projection":"投影无效"}
STATUSES.update({"ref_"+k:"参照"+v for k,v in list(STATUSES.items()) if k!="ok"})
LIGHTS = {"unknown":"明暗未知", "light":"光照区", "shadow":"阴影区"}
CSV_HEADER = ("id","lon_deg","lat_deg","sigma_xy_m","column","row","light")
REL_HEADER = ("id","ref_column","ref_row","column","row","light")
DRAFT_COLUMN = "planar_draft_v1"
MAX_ROWS = 1000


def eligible(layer):
    return layer.get("kind") in ("ortho", "geometry", "dom_fusion", "mosaic") and layer["type"] in ("visual", "image")


def _text(v, n, title):
    if (not isinstance(v, str) or not 0<len(v.strip())<=n or not v.isprintable()
            or v.strip().startswith(("+","-","@","="))):
        raise ValidationError(f"请核对{title}，限 {n} 个可见字符，开头不能用公式符号")
    return v.strip()


def _slot(v):
    return None if not v.strip() else float(v)


def _point(x,y):
    if x is None and y is None:
        return None
    if any(type(v) not in (float,int) or not -1e7<=v<=1e7 for v in (x,y)):
        raise ValidationError("列和行应同时填写数字，未量测时请同时留空")
    return [float(x),float(y)]


def records(raw, relative):
    """Both CSV and manual rows pass through exactly the same checks."""
    keys = REL_HEADER if relative else CSV_HEADER
    if isinstance(raw,str):
        reader = csv.DictReader(StringIO(raw.lstrip("\ufeff")),strict=True)
        try:
            header=reader.fieldnames or []
            if (len(set(header))!=len(header) or set(header)-set(keys) or
                    set(keys)-{"column","row","light"}-set(header)):
                raise ValidationError("请按模板填写列名 "+",".join(keys))
            rows=[]
            for r in reader:
                if None in r or None in r.values() or len(rows)>=MAX_ROWS:
                    raise ValidationError(f"请核对 CSV 第 {reader.line_num} 行的列数，单次最多 {MAX_ROWS} 点")
                rows.append({k:v.strip() if k in ("id","light") else _slot(v) for k,v in r.items()})
        except ValidationError:
            raise
        except (ValueError,csv.Error) as exc:
            raise ValidationError(f"CSV 第 {reader.line_num} 行无法读取，请检查分隔符与数字") from exc
    else:
        rows=raw
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_ROWS:
        raise ValidationError(f"每次请提供 1–{MAX_ROWS} 个不同地物")
    normalized=[]
    seen=set()
    for n,row in enumerate(rows,1):
        try:
            check_keys(row,("id",),keys)
            code=_text(row["id"],72,"点号")
            light=row.get("light","unknown")
            if light=="":
                light="unknown"
            if not isinstance(light,str) or light not in LIGHTS:
                raise ValidationError("明暗分区应为 light、shadow 或 unknown")
            a=_point(row.get("column"),row.get("row"))
            if relative:
                b=_point(row.get("ref_column"),row.get("ref_row"))
                datum=(b or [None,None])+[None]
            else:
                b=survey.normalize(dict(kind="horizontal",id=code,source="CSV",frame=survey.FRAME,
                              **{k:row.get(k) for k in survey.PLANAR}))
                datum=[b[k] for k in survey.PLANAR]
            for key in [("id",code.casefold()),("a",*a) if a else None,
                        (("b",*datum[:2]) if relative else ("ground",*_location(*datum[:2])))
                        if datum[0] is not None else None]:
                if key is not None:
                    if key in seen:
                        raise ValidationError("点号、地面位置或量测位置重复，请合并同一地物")
                    seen.add(key)
            normalized.append(dict(zip(keys,[code,*datum[:2 if relative else 3],*(a or [None,None]),light])))
        except ValidationError as e:
            raise ValidationError(f"第 {n} 个点 · {e}") from e
    return normalized


def _location(lon,lat):
    return [0. if abs(lat)==90 else round((lon+180)%360-180,9),round(lat,9)]


def _parse(book, layer, raw, relative):
    """An exported draft may have unfinished fields. It is never a valid run request."""
    if not isinstance(raw,str) or DRAFT_COLUMN not in raw.partition("\n")[0]:
        return dict(rows=records(raw,relative))
    reader=csv.DictReader(StringIO(raw.lstrip("\ufeff")),strict=True)
    rows=[]
    try:
        header=reader.fieldnames
        if header not in ([*CSV_HEADER,DRAFT_COLUMN],[*REL_HEADER,DRAFT_COLUMN]):
            raise ValidationError("草稿列名已变化，请使用原始草稿或按模板导入点表")
        for item in reader:
            if None in item or None in item.values() or len(rows)>=MAX_ROWS:
                raise ValidationError(f"请核对草稿第 {reader.line_num} 行的列数，单次最多 {MAX_ROWS} 点")
            context=item.pop(DRAFT_COLUMN)
            if not rows:
                draft=json.loads(context)
            elif context:
                raise ValidationError("草稿包含多份量测依据，请分开导入")
            code=item["id"]
            if code.strip():
                _text(code,72,"点号")
            if item["light"] not in LIGHTS:
                raise ValidationError("请核对草稿中的明暗区")
            row={k:v if k in ("id","light") else _slot(v) for k,v in item.items()}
            if any(not math.isfinite(v) for v in row.values() if isinstance(v,float)):
                raise ValidationError("量测数值应为有限数字")
            rows.append(row)
    except ValidationError:
        raise
    except (csv.Error,ValueError,RecursionError) as exc:
        raise ValidationError(f"草稿第 {reader.line_num} 行无法读取，请核对格式") from exc
    if not rows:
        raise ValidationError("草稿没有量测行")
    check_keys(draft,("task_id","run","version","layer","purpose","peer","source","source_version","limit_m","index"))
    if (draft["task_id"],draft["run"],draft["version"],draft["layer"])!=(book.tid,book.rid,book.version,layer):
        raise ValidationError("草稿与当前任务、运行或图层版本不符，请在原图 A 上恢复")
    kind=draft["purpose"]
    if not isinstance(kind,str) or kind not in LABELS or header!=[*(REL_HEADER if kind=="relative" else CSV_HEADER),DRAFT_COLUMN]:
        raise ValidationError("草稿类型不符，请核对检查用途与参照图")
    if (kind=="relative")!=relative:
        raise ValidationError(f"请切换至「{LABELS[kind]}」后恢复草稿")
    if draft["peer"] is not None:
        peer=draft["peer"]
        check_keys(peer,("run","layer","version"),("band",))
        if (not relative or peer.get("band",1)!=1 or
                any(not isinstance(peer[k],str) or not peer[k] for k in ("run","layer","version"))):
            raise ValidationError("参照图版本无效")
    elif relative and any(p[k] is not None for p in rows for k in ("ref_column","ref_row")):
        raise ValidationError("草稿缺少量测时的参照图 B")
    for key,limit in (("source",160),("source_version",64)):
        v=draft[key]
        if not isinstance(v,str) or len(v)>limit or v and not v.isprintable():
            raise ValidationError("请核对草稿参照来源及版本")
    number(draft["index"],0,len(rows)-1,integer=True)
    limit=draft["limit_m"]
    if limit is not None and (type(limit) not in (float,int) or not -math.inf<limit<math.inf):
        raise ValidationError("单点偏差提示值应为有限数字，单位为米")
    return dict(rows=rows,draft=draft)


def _stats(values):
    z=sorted(v for v in values if v is not None)
    n=len(z)
    if not n:
        return {"n":0}
    mid=median(z)
    errors=sorted(abs(v) for v in z)
    def q(p):
        i=(n-1)*p
        return errors[int(i)]+(errors[math.ceil(i)]-errors[int(i)])*(i-int(i))
    return dict(n=n,mean=math.fsum(z)/n,median=mid,mae=math.fsum(errors)/n,
                rmse=math.sqrt(math.fsum(v*v for v in z)/n),nmad=1.4826*median(abs(v-mid) for v in z),
                p90=q(.9),p95=q(.95),minimum=z[0],maximum=z[-1],max_abs=errors[-1])


def statistics(rows,limit=None):
    ok=[p for p in rows if p["status"]=="ok"]
    return dict(total=len(rows),n=len(ok),east=_stats(p["east_m"] for p in ok),
                north=_stats(p["north_m"] for p in ok),radial=_stats(p["radial_m"] for p in ok),
                over=sum(p["radial_m"]>limit for p in ok) if limit is not None else None,
                statuses=dict(Counter(p["status"] for p in rows)))


def _classify(row,layer,sources):
    c=row["image"].get("context",{})
    ident=c.get("source")
    src=sources.get(ident,{})
    support=c.get("support")
    row.update(sensor=layer.get("sensor") or src.get("sensor") or "unknown",product=src.get("product"),
               terrain=("reviewed" if support is not None and int(support)&4096
                        else "unknown" if support is None or int(support) & (64|2048)
                        else "reviewed" if int(support)&4096 else "lola" if int(support)&16
                        else "interpolation" if int(support)&8 else "observed"))
    risk=c.get("fallback")
    row["quality"]="unknown" if risk is None else "fallback" if risk else "regular"


def _strata(rows,limit):
    result={}
    for by in ("sensor","terrain","light","quality"):
        groups=defaultdict(list)
        for p in rows:
            groups[p[by]].append(p)
        result[by]={k:statistics(v,limit) for k,v in groups.items()}
    return result


def _distribution(grid,rows,limit):
    """Describe the sampling pattern. Never infer an area accuracy from occupied bins."""
    x0,y0,x1,y1=grid["extent"]
    cells=[[] for _ in range(16)]
    for k,r in enumerate(rows):
        if r["status"]=="ok":
            x,y=r["ref"]["xy"]
            i=min(3,max(0,int(4*(x-x0)/(x1-x0))))
            j=min(3,max(0,int(4*(y1-y)/(y1-y0))))
            cells[4*j+i].append(k)
    active=[None]*16
    if "mask" in grid:
        try:
            from shapely.geometry import box,shape
            polygon=shape(grid["mask"])
            if polygon.is_valid:
                dx,dy=(x1-x0)/4,(y1-y0)/4
                for k in range(16):
                    j,i=divmod(k,4)
                    rect=box(x0+i*dx,y1-(j+1)*dy,x0+(i+1)*dx,y1-j*dy)
                    active[k]=bool(cells[k]) or polygon.intersection(rect).area>0
        except ImportError:
            pass  # Optional geometry dependency. Keep support unknown on old installations.
    result=[]
    for k,indices in enumerate(cells):
        stats=_stats(rows[i]["radial_m"] for i in indices)
        result.append(dict(in_region=active[k], n=len(indices), rmse_m=stats.get("rmse"),
                           over=sum(rows[i]["radial_m"]>limit for i in indices) if limit is not None else None,
                           worst=max(indices,key=lambda i:rows[i]["radial_m"],default=None)))
    return result

def _basis(book,key):
    layer=book.layer(key)
    if not eligible(layer):
        raise ValidationError("请先选中 DOM、正射影像或球面投影主图层")
    return dict(run=book.rid,layer=key,kind=layer["kind"],sha256=layer["sha256"],
                task_id=book.tid,hash=book.state["hash"],grid=fingerprint(book.grids[layer["grid"]]))


def _ledger_keys(source,items):
    keys=set()
    for p in items:
        keys.update((fingerprint(["id",source.casefold(),p["id"].casefold()]),
                     fingerprint(["xy",*_location(p["lon_deg"],p["lat_deg"])])))
    return keys


def _network(book,source,items):
    return network_history(book.path.parents[2],book.tid,book.snap,source,items)


def network_history(root,tid,snap,source,items,vertical=False,*,used=None):
    """Never pass held-out reference coordinates to an editing or fitting API."""
    from . import control_network as control, joint_adjustment as joint
    camera=snap.get("camera_solution") or {}
    if "components" in camera or "ortho_bindings" in snap:
        components=camera.get("components")
        ortho=components is None
        if ortho:
            links=[snap.get("upstream"),*snap.get("additional_parents",[])]
            bindings=snap["ortho_bindings"]
            if len(bindings)!=len(links) or not all(b and b.get("id") for b in bindings):
                return None,["正射组缺少对应相机版本，检查点独立性待查。"]
            by_run={link["id"]:b["id"] for link,b in zip(links,bindings,strict=True) if link}
            if (len(by_run)!=len(links) or set(by_run)!=set(s.get("source_run") for s in snap["scenes"]) or
                    any(by_run[s["source_run"]]!=s.get("camera_id") for s in snap["scenes"])):
                return None,["原正射与相机版本未逐组对应，检查点独立性待查。"]
            components=[dict(binding=b) for i,b in enumerate(bindings) if b not in bindings[:i]]
        if used is None:
            used=_ledger_keys(source,items)
        proofs=[]
        warnings=[]
        for component in components:
            proof,issues=network_history(root,tid,{"binding":component.get("binding")},source,items,vertical,used=used)
            warnings.extend(issues)
            if not proof or not ortho and proof["network_sha256"]!=component.get("network_sha256"):
                warnings.append("分组控制网或相机版本无法核实，检查点独立性待查。")
            else:
                proofs.append(proof)
        if not proofs or len(proofs)!=len(components):
            return None,list(dict.fromkeys(warnings or ["缺少完整的分组相机版本，不能核实独立性。"]))
        return {"components":proofs},list(dict.fromkeys(warnings))
    binding=camera.get("binding") or snap.get("binding")
    if not binding:
        return None,["该版本缺少可复核的联合相机与控制网记录，无法排除同源影响。"]
    try:
        run=control._run(root,tid,binding["run_id"])
        state,model=joint._read(joint._work(run,binding["id"]))
        net,token=control._version(run,control._state(run),binding["version"])
        if (token!=state["network_sha256"] or state["solution_sha256"]!=binding["solution_sha256"]
                or state["version"]!=binding["version"]):
            raise ValidationError("相机解与网络不符")
    except (OSError,KeyError,ValueError,ValidationError):
        return None,["原控制网或相机版本无法核实，检查点独立性待查。"]
    if used is None:
        used=_ledger_keys(source,items)
    reasons=[]
    if vertical and model.get("laser"):
        reasons.append("联合相机引用了激光控制面，外部点与控制轨道的隔离尚未核实。")
    for t in net.get("overrides",{}).values():
        g=t.get("ground")
        if not g:
            continue
        same=fingerprint(["id",g["source"].casefold(),g["id"].casefold()]) in used
        if "lon_deg" in g:
            same |= bool(_ledger_keys(g["source"],[g]) & used)
        if same:
            if t["status"]=="fit":
                reasons.append("存在拟合用地控点。")
            elif t["status"]=="tune":
                reasons.append("存在调参用地控点。")
            else:
                reasons.append("部分地控已出现在上游控制网中，可能用于方案比较。")
        if t["status"]=="fit" and source.casefold()==g["source"].casefold():
            reasons.append("检查与地控来自同一资料，存在共同系统误差。")
    return dict(binding=binding,network_sha256=token),list(dict.fromkeys(reasons))


@contextmanager
def _connect(book,create=False):
    """Per-task database; the receipt and check-point history commit together."""
    file=book.path.parent/"horizontal.sqlite"
    if any(path.is_symlink() for path in (file,file.with_name(file.name+"-wal"),file.with_name(file.name+"-shm"),
                                         file.with_name(file.name+"-journal"))):
        raise ValidationError("平面检验记录路径异常，请检查任务存储")
    if not create and not file.exists():
        yield None
        return
    try:
        with closing(sqlite3.connect(file.as_uri()+("?mode=rwc" if create else "?mode=ro"),uri=True,timeout=15)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            with db:
                if create:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS reports (
                            id TEXT PRIMARY KEY, request TEXT NOT NULL UNIQUE, basis TEXT NOT NULL,
                            header TEXT NOT NULL, report TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS exposure (
                            feature TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, seen TEXT NOT NULL,
                            PRIMARY KEY(feature,id));
                    """)
                    db.execute("BEGIN IMMEDIATE")
                yield db
    except sqlite3.Error as e:
        raise ValidationError("无法读取或写入平面检验记录。请核对磁盘空间与任务目录") from e


def _read(db,ident):
    if db is None or not isinstance(ident,str) or not re.fullmatch("[0-9a-f]{64}",ident):
        raise ValidationError("请选择一份已保存的平面检验")
    row=db.execute("SELECT report FROM reports WHERE id=?",(ident,)).fetchone()
    if not row:
        raise ValidationError("该任务没有此平面检验")
    report=json.loads(row[0])
    if fingerprint(report)!=ident or report.get("schema")!=SCHEMA:
        raise ValidationError("平面检验记录或版本发生变化，无法使用")
    return dict(id=ident,**report)


def get(book,layer,ident):
    with _connect(book) as db:
        report=_read(db,ident)
    if report["basis"]!=_basis(book,layer):
        raise ValidationError("平面检验与当前图层或版本不一致，请使用量测时的原图")
    book.verify()
    book.file(layer)
    return report


def history_index(book,layer=None):
    """Keep unreadable headers separate from verified detail. Never follow a changed pointer."""
    key=fingerprint(_basis(book,layer)) if layer else None
    rows,skipped=[],0
    with _connect(book) as db:
        if db is not None:
            # Let one undecodable row fail locally instead of breaking cursor iteration.
            records=db.execute("SELECT CAST(id AS BLOB),CAST(header AS BLOB) FROM reports "
                               "WHERE (? IS NULL OR basis=?) ORDER BY rowid DESC",(key,key))
            for raw,header in records:
                try:
                    ident=raw.decode("ascii") if raw else ""
                    info=json.loads(header)
                except (ValueError,TypeError,RecursionError):
                    info=None
                if (not isinstance(info,dict) or not re.fullmatch("[0-9a-f]{64}",ident)
                        or info.get("id")!=ident or layer and
                        (info.get("run",book.rid)!=book.rid or info.get("layer",layer)!=layer)):
                    skipped+=1
                else:
                    rows.append(info)
    return rows,skipped


def history(book,layer=None):
    return history_index(book,layer)[0]


def _audit(db,book,settings,items):
    purpose=settings["purpose"]
    if purpose=="relative":
        return None,[],set()
    keys=_ledger_keys(settings["source"],items)
    reasons=[]
    camera=None
    if purpose=="check":
        camera,reasons=_network(book,settings["source"],items)
        if not settings.get("source_version"):
            reasons.append("参照资料版本缺失。请核实来源批次，另用未参与检验的地物进行终检。")
        if book.state["status"] not in ("succeeded","partial"):
            raise ValidationError("终检前须完成本次运行并冻结产品")
        if settings["basis"]["kind"]=="geometry":
            reasons.append("球面投影未消除地形位移。")
    # Bind repeated exposures to products already frozen before the first reveal.
    flags=set()
    for key in keys:
        for previous,seen in db.execute("SELECT kind,seen FROM exposure WHERE feature=?",(key,)):
            if previous=="check":
                if purpose=="tune":
                    raise ValidationError("终检组不能用于调参。请另选地物并保留最终检查组")
                if datetime.fromisoformat(seen)<=datetime.fromisoformat(book.state["updated_at"]):
                    flags.add("部分终检点早于本产品冻结时就已使用，请另选未使用的检查点。")
                if purpose=="check" and db.execute("""SELECT 1 FROM exposure e JOIN reports r ON e.id=r.id
                        WHERE feature=? AND basis=? AND kind='check'""",(key,fingerprint(settings["basis"]))).fetchone():
                    flags.add("本产品已有这些点的终检记录，重复量测仅作复核。")
            elif purpose=="check":
                flags.add("部分点已用于开发或同源对照。")
    # Keep all prior independence checks, but an unmeasured row has revealed
    # no image residual. It must not consume a future check point.
    measured=_ledger_keys(settings["source"],[p for p in items if p["column"] is not None])
    return camera,reasons+sorted(flags),measured


def _report(db,book,settings,items,observed,layer,request):
    camera,reasons,keys=_audit(db,book,settings,items)
    rows=[]
    series=book.snap.get("scenes",[])
    src={i+1:v for i,v in enumerate(series)}
    if layer["kind"] in ("geometry","ortho"):
        stage=next(x for x in book.snap["steps"] if x["id"]==layer["step"])
        src[None]=dict(product=book.snap["images"][stage["index"]]["product_id"])
    for record,sample in zip(items,observed,strict=True):
        row={**record,**sample}
        _classify(row,layer,src)
        rows.append(row)
    limit=settings["limit_m"]
    stats=statistics(rows,limit)
    grid=book.grids[layer["grid"]]
    distribution=_distribution(grid,rows,limit)
    cells=[cell["n"] for cell in distribution]
    purpose=settings["purpose"]
    evidence=("no_evidence" if not stats["n"] else "external_samples" if purpose=="check" and not reasons
              else "dependent" if purpose=="check" else purpose)
    target=(book.snap.get("targets") or {}).get("settings",{}).get("horizontal_m")
    sigma=max((r["sigma_xy_m"] for r in rows if r["status"]=="ok" and purpose!="relative"),default=None)
    reliable=sigma is not None and target is not None and math.sqrt(2)*sigma<target
    notes=["仅适用于有量测的地物。分量按参照点的当地正东、正北计算，极点方向未定义。"]
    if purpose=="relative":
        notes.append("各自量取同一地物，以当前图 A 减参照图 B。只反映两图相对位移。")
    elif purpose=="check":
        notes.append("外部点独立性依赖用户核对来源、版本及使用历史。统计含参照点和影像量测误差。")
        if target is not None and sigma is not None and not reliable:
            notes.append("有效参照点中有按等方差估计的平面标准误不小于目标，请换用误差更小的点表。")
    else:
        notes.append("本组用于对照，独立平面精度未检验。")
    if not stats["n"]:
        notes.append("没有同时有效的量测，精度未检验。")
    elif any(not cell["n"] and cell["in_region"] is not False for cell in distribution):
        notes.append("部分分区没有有效检查点，未检区域不能外推。")
    stamp=now()
    report=dict(schema=SCHEMA,created=stamp,**settings,rows=rows,camera=camera,
                evidence=evidence,reasons=reasons,notes=notes,stats=stats,groups=_strata(rows,limit),cells=cells,
                reference_sigma_max_m=sigma,target_m=target,meets_sample_target=(stats["radial"]["rmse"]<=target
                    if reliable and evidence=="external_samples" else None),
                distribution=distribution,area_accuracy="not_evaluated")
    ident=fingerprint(report)
    header=dict(id=ident,created=stamp,kind=purpose,evidence=evidence,n=stats["n"],total=stats["total"],
                rmse=stats["radial"].get("rmse"),layer=layer["id"],run=book.rid)
    db.execute("INSERT INTO reports VALUES(?,?,?,?,?)",(ident,request,fingerprint(settings["basis"]),
               json.dumps(header),json.dumps(report,ensure_ascii=False,allow_nan=False)))
    db.executemany("INSERT INTO exposure VALUES(?,?,?,?)",((k,ident,purpose,stamp) for k in keys))
    return dict(id=ident,**report)

def compare(left,right):
    """Use the same stable survey IDs AND identical reference values on the two products."""
    if (left["purpose"]=="relative" or right["purpose"]=="relative") and left.get("peer")!=right.get("peer"):
        raise ValidationError("两次相对量测的参照影像不同，无法逐点比较")
    if (left["source"]!=right["source"] or left["frame"]!=right["frame"] or
            left.get("source_version")!=right.get("source_version")):
        raise ValidationError("仅能比较同一来源、版本和框架的参照点")
    def index(report):
        return {s["id"].casefold():s for s in report["rows"]}
    l,r=index(left),index(right)
    pairs=[]
    mismatch=0
    for k in sorted(l.keys()&r.keys()):
        a,b=l[k],r[k]
        if any(a.get(key)!=b.get(key) for key in ("lon_deg","lat_deg","sigma_xy_m","ref_column","ref_row")):
            mismatch+=1
        elif a["status"]==b["status"]=="ok":
            pairs.append((a,b))
    return dict(count=len(pairs),mismatch=mismatch,previous=statistics([a for a,b in pairs]),
                current=statistics([b for a,b in pairs]),sample_ids=[a["id"] for a,b in pairs],
                left_total=len(l),right_total=len(r))


def _validate_request(book,data):
    kind=data["purpose"]
    if not isinstance(kind,str) or kind not in LABELS:
        raise ValidationError("请指定检查点用途")
    if data.get("confirm",False) is not (kind=="check"):
        raise ValidationError("终检前请核实点源、框架及独立性，冻结产品并确认用途")
    if kind!="relative" and (data.get("frame")!=survey.FRAME or data.get("peer") is not None):
        raise ValidationError("请核实并选择 MOON_ME_DE421 框架，使用行星中心纬度、东经与米制误差")
    if book.state["status"] in ("running","queued"):
        raise ValidationError("当前运行仍在更新，请等待产品冻结后再进行检验")
    version=data.get("source_version")
    if kind=="relative" and version is not None:
        raise ValidationError("相对配准按参照图层版本核对，不使用点表版本")
    return dict(basis=_basis(book,data["layer"]),purpose=kind,
                source_version=_text(version,64,"参照资料版本") if version not in (None,"") else None,
                source=_text(data.get("source"),160,"参照来源及版本") if kind!="relative" else "registered_image",
                frame=survey.FRAME if kind!="relative" else "registered_moon_grid",
                limit_m=None if data.get("limit_m") is None else number(data["limit_m"],.001,100000),
                confirm=kind=="check")


def run(views,book,data):
    settings=_validate_request(book,data)
    layer=book.layer(data["layer"])
    relative=settings["purpose"]=="relative"
    rows=records(data["rows"],relative)
    if settings["purpose"]=="check" and not any(p["column"] is not None for p in rows):
        raise ValidationError("外部终检还没有量测点，请先在图 A 上量测，或导出草稿稍后继续")
    entry=book.entry(layer["id"],mask=True)
    ctx={}
    context_keys={}
    if layer["kind"]=="dom_fusion":
        if layer["role"]=="product":
            context_keys=dict(source="source",support="support",fallback="fallback",risk="risk")
        elif layer["type"]=="image":
            context_keys=dict(source=layer["role"]+"_source")
    elif layer["kind"]=="ortho":
        context_keys=dict(support="support",visibility="visibility")
    for name,role in context_keys.items():
        key=layer["step"]+"/"+role
        if key in book.layers and book.layer(key)["grid"]==layer["grid"]:
            ctx[name]=book.entry(key)
    req=dict(action="planar",entry=entry,context=ctx,measured=[_point(p["column"],p["row"]) for p in rows])
    peer=None
    if relative:
        arg=data.get("peer")
        check_keys(arg,("run","version","layer"),("band",))
        if (not isinstance(arg["run"],str) or not isinstance(arg["version"],str)
                or not arg["version"] or arg.get("band",1)!=1):
            raise ValidationError("请选定参照图层 B")
        peer=views.books.get(book.tid,arg["run"],arg["version"])
        settings["peer"]=_basis(peer,arg["layer"])
        b=req["peer"]=peer.entry(arg["layer"],mask=True)
        if (settings["peer"]["sha256"]==layer["sha256"] or b["grid"]["proj"]!=entry["grid"]["proj"]
                or peer.state["status"] in ("running","queued")):
            raise ValidationError("请选用另一幅已完成、投影相同且内容不同的参照图")
        req["reference"]=[_point(p["ref_column"],p["ref_row"]) for p in rows]
    else:
        req["reference"]=[[p["lon_deg"],p["lat_deg"]] for p in rows]
    settings["support"]={k:v["layer"]["sha256"] for k,v in ctx.items()}
    request=fingerprint([SCHEMA,settings,rows])
    with _connect(book) as db:
        if db:
            match=db.execute("SELECT id FROM reports WHERE request=?",(request,)).fetchone()
            if match:
                return _read(db,match[0])
    # A product may have a valid timestamp but changed content. Rehash at inspection time.
    for e in [entry,*ctx.values()]:
        book.file(e["layer"]["id"],full=True)
    if peer:
        peer.file(settings["peer"]["layer"],full=True)
    observed=views.analysis.run(views.prefix(),req,seconds=180)
    book.verify()
    for e in [entry,*ctx.values()]:
        book.file(e["layer"]["id"])
    if peer:
        peer.verify()
        peer.file(settings["peer"]["layer"])
    with _connect(book,True) as db:
        return _report(db,book,settings,rows,observed,layer,request)


def request(views,tid,rid,op,data):
    spec={"setup":((),()),"parse":(("rows","relative"),()),"run":(("purpose","rows"),("source","source_version","frame","limit_m","confirm","peer")),
          "read":(("id",),()),"compare":(("id","previous"),())}
    if op not in spec:
        raise ValidationError("未知平面检验操作")
    required,optional=spec[op]
    check_keys(data,("version","layer",*required),optional)
    if not isinstance(data["version"],str) or not data["version"]:
        raise ValidationError("请选择冻结图层")
    book=views.books.get(tid,rid,data["version"])
    layer=data["layer"]
    _basis(book,layer)
    if op=="parse":
        if type(data["relative"]) is not bool:
            raise ValidationError("请核对模板类型")
        return _parse(book,layer,data["rows"],data["relative"])
    if op=="setup":
        return dict(history=history(book),statuses=STATUSES,max_rows=MAX_ROWS,
                    target_m=(book.snap.get("targets") or {}).get("settings",{}).get("horizontal_m"))
    if op=="run":
        try:
            with locked(book.path.parent.parent/"horizontal.lock"):
                views.production.store.get_task(tid)
                return run(views,book,data)
        except BlockingIOError as e:
            raise ValidationError("已有平面检验或任务清理正在执行，请稍后再试") from e
    result=get(book,layer,data["id"])
    if op=="compare":
        with _connect(book) as db:
            other=_read(db,data["previous"])
        return compare(other,result)
    return result
