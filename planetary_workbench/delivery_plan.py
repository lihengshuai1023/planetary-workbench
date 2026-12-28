"""Plan an immutable local delivery. The client selects only registered IDs."""
from pathlib import Path
import os
import re

from . import archive_files as archive, delivery_pdf, production, planar_check, result_review
from .auditstate import fingerprint
from .domain import ValidationError
from .height_sampling import sampling
from .production_inputs import check_source
from .result_issues import evidence,PRIMARY,REASONS
from .result_report import comparison_only,guarded_height,height_evidence,layer_info,safe,planar_data
from .result_view import check_keys,number

QGIS_PYTHON=Path("/usr/bin/python3")
MIB=1024**2
BASE_OPTS=dict(format="cog",pdf=True,qgis=False,gpkg=True,diagnose=True,contour_m=None,
               inputs=False,clouds=False,joint_points=False,spots=False,extras_ack=False,check=None,xy=None,xy_points=False,series=None)
VERSION=2
ATTACHMENTS={"inputs":("input","输入影像"),"clouds":("cloud","原始点云"),
             "joint_points":("joint-points","逐点联合表"),"spots":("spots","逐点高差表")}


def capabilities():
    return dict(pdf=bool(delivery_pdf.engine()),
                qgis=QGIS_PYTHON.is_file() and Path("/usr/share/qgis/python/qgis").is_dir())


def current_book(views,tid,rid,version):
    # The viewer may reuse a cached layer index for a minute. Check the actual
    # reports and file attributes again at the two export decision points.
    if not isinstance(version,str) or not version:
        raise ValidationError("请先打开要交付的成果版本")
    root=views.books.get(tid,rid)
    if (root.tid!=tid or root.rid!=rid or root.version!=version
            or root.state.get("task_id")!=tid or root.state.get("id")!=rid):
        raise ValidationError("交付来源、任务或成果版本已改变，请重新打开成果")
    return root


def associated(views,root):
    """Follow only frozen ancestor runs, never the currently active task version."""
    books=[root]
    seen={root.rid:root}
    def visit(source,depth,ancestors):
        main=source.snap.get("upstream")
        extra=source.snap.get("additional_parents",[])
        if extra and (not main or len(extra)>31 or source.snap["options"]["mode"] not in ("terrain_fusion","dom_fusion")
                      or len({r["id"] for r in [main,*extra]})!=len(extra)+1):
            raise ValidationError("跨组来源记录不完整或重复")
        for link in ([main,*extra] if main else []):
            if depth>=6 or link["id"] in ancestors or (link["id"] not in seen and len(books)>=68):
                raise ValidationError("上游来源过多或形成循环，请核对运行记录")
            shared=link["id"] in seen
            book=seen[link["id"]] if shared else views.books.get(root.tid,link["id"])
            if shared and not (source.snap["options"]["mode"]=="final_ortho" and
                               book.snap["options"]["mode"]=="terrain_fusion"):
                raise ValidationError("上游引用异常重复，请核对运行记录")
            if (getattr(book,"tid",root.tid)!=root.tid or book.state.get("task_id",root.tid)!=root.tid
                    or book.rid!=link["id"] or book.state["hash"]!=link["hash"]
                    or book.state["status"] in production.ACTIVE
                    or ("revision" in link and link["revision"]!=book.state.get("revision"))):
                raise ValidationError("上游版本已改变，请重新检查")
            # 单组也可能在主产品已打开后重试某一步，运行方案摘要本身不会改变。
            reports=link.get("reports") or {}
            rows={rec["id"]:fingerprint(rec) for rec in book.state["completed"]
                  if rec["id"] in reports and rec["id"] not in book.invalid}
            if not reports or rows!=reports:
                raise ValidationError("引用的上游成果已变化，请重新核对来源")
            if shared:
                continue
            seen[book.rid]=book
            books.append(book)
            visit(book,depth+1,ancestors|{book.rid})
    visit(root,0,{root.rid})
    return books


def _height_summary(snap,report):
    """Use the same frozen sampling and evidence rules for either export entry."""
    report=guarded_height(report,snap.get("laser"),snap["options"],snap.get("validation"))
    how=sampling(snap["options"],report)
    status=height_evidence(dict(report,sampling_source=how["sampling_source"]))
    if comparison_only(snap,status):
        how["comparison_only"]=True
    return dict(status=status,**how)


def _primary_inspection(books,layer):
    root=books[0]
    snap=root.snap
    report=root.steps[layer["step"]]["result"].get("validation")
    if not isinstance(report,dict):
        report={}
    details=_height_summary(snap,report)
    # associated() verified the frozen chain. Only identify the actual DEM
    # sampled by this check, never a different ancestor with a similar name.
    link=snap.get("upstream") or {}
    step=snap["options"].get("step_id")
    layers=report.get("layers")
    if (len(books)<2 or not isinstance(step,str) or step not in link.get("reports",{})
            or not isinstance(layers,list) or not layers or not isinstance(layers[0],dict)):
        return details
    parent=books[1]
    dem=parent.layers.get(step+"/product")
    if (link.get("id")==parent.rid==snap["options"].get("parent_id",parent.rid)
            and dem and dem["kind"]=="dem" and layers[0].get("role")=="product"
            and layers[0].get("sha256")==dem["sha256"]):
        details.update(parent=parent.rid,step=step)
    return details


def checks(views,books):
    """Discover candidates. The quality view also needs stale ones to flag missing evidence."""
    if books[0].snap["options"]["mode"]=="height_check":
        return []
    parents={b.rid:b for b in books if any(a["kind"]=="dem" for a in b.layers.values())}
    if not parents:
        return []
    result=[]
    root=books[0]
    for p in sorted(root.path.parent.iterdir(),key=lambda p:p.name):
        if p.is_symlink() or not re.fullmatch("[a-f0-9]{32}",p.name):
            continue
        try:
            s=production.document(p/"state.json")
            if s["status"]!="succeeded" or not any(a["kind"]=="height_check" for a in s["completed"]):
                continue
            data=production.snapshot_for(p,s)
            link=data.get("upstream",{})
            src=parents.get(link.get("id"))
            if not src or link["hash"]!=src.state["hash"] or link.get("revision")!=src.state["revision"]:
                continue
            step=data["options"]["step_id"]
            if (step not in src.steps or step in src.invalid or data["options"]["mode"]!="height_check"
                    or link.get("reports",{}).get(step)!=fingerprint(src.steps[step])):
                continue
            layer=src.layer(step+"/product")
            v=s["completed"][-1]["result"]["validation"]
            if not isinstance(v.get("status"),str) or v["layers"][0]["sha256"]!=layer["sha256"]:
                continue
            # The selected height check contributes its own rasters. Record their
            # origin without opening every historic check or exposing paths.
            items=[dict(id=step["id"]+"/"+f["role"],role=f["role"],sha256=f["sha256"],size=f["size"])
                   for step in s["completed"] if step["kind"]=="height_check"
                   for f in step["files"] if f["name"].endswith(".tif")]
            result.append(dict(id=p.name,version=s["hash"],record=fingerprint(s["completed"]),items=items,
                        parent=src.rid,step=step,**inventory(data,s,{}),
                        label=layer["title"],purpose=v.get("purpose"),date=s["updated_at"][:10],
                        **_height_summary(data,v)))
        except (OSError,KeyError,ValueError,TypeError,IndexError,AttributeError):
            continue
    return result


def _check_book(views,tid,check):
    # No cached version here. Recheck the step records and registered file attributes
    # without reading raster data. Full file verification still runs at export.
    if check.get("sampling_source")=="conflict":
        raise ValidationError("高程检验的取样记录与冻结方案不一致，请核对原始记录")
    book=views.books.get(tid,check["id"])
    if (book.invalid or book.tid!=tid or book.rid!=check["id"]
            or book.state["hash"]!=check["version"] or book.state["status"]!="succeeded"
            or book.snap["options"]["mode"]!="height_check"
            or book.snap["options"].get("parent_id",check["parent"])!=check["parent"]
            or fingerprint(book.state["completed"])!=check["record"]
            or not any(a["kind"]=="height_check" and a["role"]=="product" for a in book.layers.values())):
        raise ValidationError("所选检验已失效，请重新打开交付面板核对本版检验")
    return book


def setup(views,root,layer):
    root_layer=root.layer(layer)
    if root_layer["role"]!="product" or root_layer["kind"]=="stereo":
        raise ValidationError("请选择有月球投影的主产品生成报告")
    if root.state["status"] in production.ACTIVE:
        raise ValidationError("请先等待当前运行完成，或暂停后核对已完成部分")
    linked=associated(views,root)
    groups=[dict(run=b.rid,mode=b.snap["options"]["mode"],version=b.version,record=fingerprint(b.state.get("completed",[])),
            **inventory(b.snap,b.state,getattr(b,"invalid",{})),
            items=[layer_info(b,k) for k in b.layers]) for b in linked]
    if root_layer["kind"]=="height_check":
        groups[0]["inspection"]=_primary_inspection(linked,root_layer)
    planar=[]
    if planar_check.eligible(root_layer):
        for summary in planar_check.history(root,layer):
            if summary["evidence"]=="external_samples":
                # 历史版本未单列参照资料批次，按最终交付报告的同一口径标明相关性。
                try:
                    report=planar_check.get(root,layer,summary["id"])
                    summary=dict(summary,evidence=planar_data(report,False)["evidence"])
                except (OSError,KeyError,ValueError,TypeError):
                    continue
            planar.append(summary)
    tid=getattr(root,"tid",root.state.get("task_id"))
    available=[]
    candidates=checks(views,linked)
    for check in candidates:
        try:
            book=_check_book(views,tid,check)
        except (OSError,KeyError,ValueError,TypeError,IndexError,AttributeError,RecursionError):
            continue
        # The snapshot identifies the plan. Receipts use the actual layer index version.
        available.append(dict(check,index_version=book.version))
    return dict(task_id=tid,runs=groups,checks=available,unavailable_checks=len(candidates)-len(available),capabilities=capabilities(),
                series=result_review.delivery_series(views,root,root_layer),
                planar=planar,
                defaults=BASE_OPTS,selected=layer,version=root.version)


def options(data,primary):
    check_keys(data,(),BASE_OPTS)
    out={**BASE_OPTS,**data}
    for k,v in BASE_OPTS.items():
        if type(v)==bool and type(out[k])!=bool:
            raise ValidationError("请重新选择交付内容")
    if out["format"] not in ("tif","cog","none"):
        raise ValidationError("请选择 GeoTIFF、COG 或只导出质检")
    if out["series"] is not None and (not isinstance(out["series"],str) or not re.fullmatch("[a-f0-9]{64}",out["series"])):
        raise ValidationError("请选择已保存的版本对照组")
    if out["qgis"] and (out["format"]=="none" or not capabilities()["qgis"]):
        raise ValidationError("QGIS 工程需勾选栅格并安装系统 PyQGIS。可先取消工程选项")
    if out["pdf"] and not capabilities()["pdf"]:
        raise ValidationError("未找到中文 PDF 组件，请安装 PyCairo 和中文字体或取消 PDF")
    if out["contour_m"] is not None:
        if not out["gpkg"] or primary["type"]!="elevation":
            raise ValidationError("等高线需选中 DEM 和 GeoPackage")
        number(out["contour_m"],.01,10000)
    if out["xy"] is not None and (not isinstance(out["xy"],str)
            or not re.fullmatch("[0-9a-f]{64}",out["xy"]) or not planar_check.eligible(primary)):
        raise ValidationError("请选择本次主产品的平面检验")
    if out["xy_points"] and not out["xy"]:
        raise ValidationError("请先选择平面检验记录再附加点位")
    if (out["inputs"] or out["clouds"] or out["joint_points"] or out["spots"] or out["xy_points"]) and not out["extras_ack"]:
        raise ValidationError("附加数据可能包含原始标签、采集时间或点位，请确认本次仅在本地保存")
    if out["check"] is not None and (not isinstance(out["check"],str)
            or not re.fullmatch("[a-f0-9]{32}",out["check"])):
        raise ValidationError("请选择同版 DEM 的检验记录")
    return out


def _registered(snap,state,invalid,option):
    """Read the frozen register. Opening the dialog does not read input files."""
    if option=="inputs":
        updated=(snap.get("camera_solution") or {}).get("updated",[])
        for i,img in enumerate(snap.get("images",[])):
            source=img.get("original") or img
            sha=state.get("input_hashes",{}).get(img["id"])
            if img.get("original"):
                if source.get("id")!=img["id"] or i>=len(updated) or updated[i].get("image_id")!=img["id"]:
                    raise ValidationError("缺少原始底片摘要映射，无法同时交付输入")
                sha=updated[i].get("input_sha256")
            yield img["id"],source,sha,safe(img.get("product_id"))
        return
    kind,role,name={"clouds":("stereo","product",None),"joint_points":("dem","joint_points","joint-points.csv"),
                    "spots":("height_check","spots","spot-residuals.csv")}[option]
    for step in state.get("completed",[]):
        if step["id"] in invalid or step["kind"]!=kind:
            continue
        if option=="joint_points" and step.get("result",{}).get("candidate"):
            continue
        files=[f for f in step["files"] if f["role"]==role]
        if not files and option=="joint_points" and not snap.get("options",{}).get("point_fusion"):
            continue
        if len(files)!=1 or (name and files[0]["name"]!=name) or (not name and not files[0]["name"].endswith(".tif")):
            raise ValidationError(ATTACHMENTS[option][1]+"缺失、重复或文件类型不符，请核对原步骤")
        yield step["id"],files[0],files[0]["sha256"],None


def _items(snap,state,invalid,option):
    role,label=ATTACHMENTS[option]
    seen=set()
    try:
        for key,source,sha,product in _registered(snap,state,invalid,option):
            size=source["size"]
            attrs=source["attrs"]
            if (not isinstance(key,str) or not key or key in seen
                    or type(size) is not int or size<=0 or not isinstance(attrs,list)
                    or len(attrs)!=5 or type(attrs[2]) is not int or attrs[2]!=size
                    or not isinstance(sha,str) or not re.fullmatch("[a-f0-9]{64}",sha)):
                raise ValidationError(label+"的登记编号、大小或摘要异常，请核对原运行")
            seen.add(key)
            yield dict(role=role,id=key,size=size,sha256=sha),source,product
    except (KeyError,TypeError,IndexError,AttributeError) as exc:
        raise ValidationError(label+"的登记信息不完整，请核对原运行") from exc


def inventory(snap,state,invalid):
    """Only disclose identifiers, sizes and digests. A bad optional asset must not block a plain report."""
    items=[]
    unavailable={}
    for option in ATTACHMENTS:
        try:
            entries=[row for row,_,_ in _items(snap,state,invalid,option)]
        except ValidationError as exc:
            unavailable[option]=str(exc)
            continue
        items.extend(entries)
    return dict(attachments=items,unavailable=unavailable,
                joint_points=any(r["role"]=="joint-points" for r in items))


def assets_for(books,opts):
    """No filename or input path from the browser. Exact verified inputs only."""
    records=[]
    seen={}
    for book in books:
        for option in ATTACHMENTS:
            if not opts.get(option):
                continue
            for row,source,product in _items(book.snap,book.state,book.invalid,option):
                sha=row["sha256"]
                if option=="inputs":
                    path=check_source(source)
                    suffix=path.suffix.lower()
                    if suffix not in (".img",".cub",".tif",".tiff"):
                        raise ValidationError("仅支持经核验的 IMG、CUB 与 TIFF 输入")
                    prefix=""
                    row["product"]=product
                else:
                    folder=production.directory(production.directory(book.path,"results"),row["id"])
                    path=production.artifact(folder,source)
                    suffix=path.suffix
                    prefix=row["role"]+"-"
                if sha in seen:
                    if seen[sha]!=(row["role"],row["size"]):
                        raise ValidationError("同一份附件的角色或大小不一致，请核对关联运行")
                    continue
                seen[sha]=(row["role"],row["size"])
                records.append(dict(row,source=str(path),attrs=source["attrs"],run=book.rid,
                    file=f"inputs/{prefix}{len(seen):03}-{sha[:12]}{suffix}"))
    for key,(kind,label) in ATTACHMENTS.items():
        if opts.get(key) and not any(r["role"]==kind for r in records):
            raise ValidationError("关联版本没有可附加的"+label+"，请取消该项")
    return records


def output_folder(views,destination):
    target=Path(archive.target_path(destination))
    if target.is_relative_to(views.production.store.data_dir):
        raise ValidationError("交付目录须位于工作台数据目录之外，避免随任务清理")
    try:
        with archive.directory(target) as fd:
            if not os.access(target,os.W_OK|os.X_OK):
                raise ValidationError("交付目录不可写，请重新选择")
            root_id=archive.identity(os.fstat(fd))
            stat=os.fstatvfs(fd)
            return target,root_id,stat.f_bavail*stat.f_frsize
    except OSError as exc:
        raise ValidationError("请选择现有的可写目录，不能含符号链接") from exc


class Plan:
    def __init__(self,views,tid,rid,data):
        check_keys(data,("version","layer","directory","options","groups"))
        root=current_book(views,tid,rid,data["version"])
        key=self.key=data["layer"]
        primary=root.layer(key)
        if primary["role"]!="product" or primary["kind"]=="stereo" or root.state["status"] in production.ACTIVE:
            raise ValidationError("请在运行结束或暂停后选取主产品")
        self.opts=opts=options(data["options"],primary)
        self.series=result_review.delivery_series(views,root,primary,opts["series"]) if opts["series"] else None
        self.planar=None
        if opts["xy"]:
            check=planar_check.get(root,key,opts["xy"])
            self.planar=planar_data(check,opts["xy_points"])
        books=self.books=associated(views,root)
        current_check=None
        if opts["check"] is not None:
            current_check=next((a for a in checks(views,books) if a["id"]==opts["check"]),None)
            if not current_check:
                raise ValidationError("所选高程检验已不可用或与本版 DEM 不匹配。请重新打开交付面板，另选检验或取消附加")
            books.append(_check_book(views,tid,current_check))
        self.directory,self.identity,available=output_folder(views,data["directory"])
        self.prefix=views.prefix()
        self.maps={}
        self.assets=assets_for(books,opts)
        self.qa,_=evidence(views.books,root,key)
        self.qa.update(bits=PRIMARY)
        self.records={}
        indexes={b.rid:(i,b) for i,b in enumerate(books)}
        groups=data["groups"]
        if not isinstance(groups,list) or len(groups)>len(books):
            raise ValidationError("请从本次运行和已绑定的上游选择图层")
        chosen=set()
        reports={b.rid:fingerprint(b.state["completed"]) for b in books}
        for group in groups:
            check_keys(group,("run","version","layers"),("record",))
            rid=group["run"]
            if not isinstance(rid,str) or rid not in indexes or rid in chosen:
                raise ValidationError("图层不属于此版本的来源")
            chosen.add(rid)
            i,book=indexes[rid]
            keys=group["layers"]
            if (book.version!=group["version"] or "record" in group and group["record"]!=reports[rid]
                    or not isinstance(keys,list) or len(keys)>len(book.layers)
                    or not all(isinstance(k,str) for k in keys) or len(set(keys))!=len(keys)):
                raise ValidationError("图层或版本已改变，请重新打开交付面板")
            if opts["format"]!="none":
                for item in keys:
                    self._add(i,book,item)
        if opts["format"]!="none" and not any(r["id"]==key and r["run"]==root.rid for r in self.records.values()):
            raise ValidationError("请选择主图层或改为只导出质检")
        if current_check and opts["format"]!="none":
            for item in books[-1].layers:
                self._add(len(books)-1,books[-1],item)
        grid=self.qa["entry"]["grid"]
        pixels=grid["width"]*grid["height"]
        if opts["diagnose"] and pixels>400_000_000:
            raise ValidationError("全区缺口诊断超过 4 亿格，请取消诊断选项，保留原格成果")
        sizes=[max(e["layer"]["size"],e["grid"]["width"]*e["grid"]["height"]*8*e["layer"]["bands"])
               for e in self.maps.values()]
        count=sum(r["size"] for r in self.assets)
        safety=320*MIB+pixels*(32 if opts["diagnose"] else 0)
        if opts["gpkg"] and opts["diagnose"]:
            safety+=pixels*28
        projected=count+2*sum(sizes)+max(sizes,default=0)+safety
        if available<projected:
            raise ValidationError(f"预计峰值需预留 {projected/1024**3:.2f} GiB，可用 {available/1024**3:.2f} GiB。请减少图层和附件或更换目录")
        # The raster index alone does not cover an updated point table or report.
        sources=[dict(id=b.rid,mode=b.snap["options"]["mode"],version=b.version,snapshot=b.state["hash"],
                      record=reports[b.rid]) for b in books]
        self.sign=fingerprint([VERSION,tid,sources,str(self.directory),self.identity,
                               opts,key,self.records,self.assets,str(self.prefix)])
        self.description=dict(hash=self.sign,task_id=tid,version=root.version,run=root.rid,layer=key,
            files=len(self.maps),assets=len(self.assets),
            asset_bytes=count,available_bytes=available,peak_bytes=projected,directory=str(self.directory),
            current=layer_info(root,key),broken=list(root.invalid),formats=opts,
            runs=sources,layers=[{k:r[k] for k in ("run","role","id","size","sha256")} for r in self.records.values()],
            attachments=[{k:r[k] for k in ("run","role","id","size","sha256")} for r in self.assets],
            source_bytes=sum(e["layer"]["size"] for e in self.maps.values()))
        if opts.get("joint_points"):
            self.description["joint_points"]=[dict(run=r["run"],size=r["size"]) for r in self.assets
                                               if r["role"]=="joint-points"]
        self.legend={k:list(v[1:]) for k,v in REASONS.items()}
        # Keep only the registered UI choices for a reopened dialog. Consent to
        # include attachments is per export, never reusable.
        self.choices=dict(version=root.version,layer=key,directory=str(self.directory),
                          title=primary["title"],options={**opts,"extras_ack":False},
                          groups=[dict(run=b.rid,version=b.version,record=reports[b.rid],layers=[
                              r["id"] for r in self.records.values() if r["run"]==b.rid]) for b in books])

    def _add(self,index,book,key):
        info=layer_info(book,key)
        name=f"layers/{index+1:02}-{book.rid[:8]}/{key.replace('/','-')}.tif"
        if not re.fullmatch("layers/[a-z0-9-]+/[a-zA-Z0-9_-]+[.]tif",name) or name in self.maps:
            raise ValidationError("图层名称重复或不适合交付")
        self.records[name]=dict(info,file=name)
        self.maps[name]=book.entry(key)

    def request(self):
        qa=self.qa
        if self.planar and self.planar.get("rows"):
            qa=dict(qa,planar=self.planar["rows"])
        return dict(maps=[dict(file=p,entry=e) for p,e in self.maps.items()],options=self.opts,qa=qa,legend=self.legend,
                    series=self.series.inputs if self.series else None)
