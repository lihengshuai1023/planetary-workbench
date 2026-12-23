"""Plan an immutable local delivery. The client selects only registered IDs."""
from pathlib import Path
import os
import re

from . import archive_files as archive, delivery_pdf, production, planar_check
from .auditstate import fingerprint
from .domain import ValidationError
from .production_inputs import check_source
from .result_issues import evidence,PRIMARY,REASONS
from .result_report import layer_info,safe,planar_data
from .result_view import check_keys,number

QGIS_PYTHON=Path("/usr/bin/python3")
MIB=1024**2
BASE_OPTS=dict(format="cog",pdf=True,qgis=False,gpkg=True,diagnose=True,contour_m=None,
               inputs=False,clouds=False,spots=False,extras_ack=False,check=None,xy=None,xy_points=False)
VERSION=1


def capabilities():
    return dict(pdf=bool(delivery_pdf.engine()),
                qgis=QGIS_PYTHON.is_file() and Path("/usr/share/qgis/python/qgis").is_dir())


def associated(views,root):
    """Follow only frozen ancestor runs, never the currently active task version."""
    books=[root]
    while link:=books[-1].snap.get("upstream"):
        if len(books)>6 or link["id"] in {b.rid for b in books}:
            raise ValidationError("上游来源形成循环，请核对运行记录")
        book=views.books.get(root.tid,link["id"])
        if book.state["hash"]!=link["hash"] or book.state["status"] in production.ACTIVE:
            raise ValidationError("上游版本已改变，请重新检查")
        books.append(book)
    return books


def checks(views,books):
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
            if not src or link["hash"]!=src.state["hash"]:
                continue
            step=data["options"]["step_id"]
            layer=src.layer(step+"/product")
            v=s["completed"][-1]["result"]["validation"]
            if v["layers"][0]["sha256"]!=layer["sha256"]:
                continue
            result.append(dict(id=p.name,version=s["hash"],parent=src.rid,step=step,
                        label=layer["title"],status=v["status"],purpose=v["purpose"],date=s["updated_at"][:10]))
        except (OSError,KeyError,ValueError,TypeError,IndexError,ValidationError):
            continue
    return result


def setup(views,root,layer):
    root_layer=root.layer(layer)
    if root_layer["role"]!="product" or root_layer["kind"]=="stereo":
        raise ValidationError("请选择有月球投影的主产品生成报告")
    if root.state["status"] in production.ACTIVE:
        raise ValidationError("请先等待当前运行完成，或暂停后核对已完成部分")
    linked=associated(views,root)
    groups=[dict(run=b.rid,mode=b.snap["options"]["mode"],version=b.version,
            items=[layer_info(b,k) for k in b.layers]) for b in linked]
    return dict(runs=groups,checks=checks(views,linked),capabilities=capabilities(),
                planar=planar_check.history(root,layer) if planar_check.eligible(root.layer(layer)) else [],
                defaults=BASE_OPTS,selected=layer,version=root.version)


def options(data,primary):
    check_keys(data,(),BASE_OPTS)
    out={**BASE_OPTS,**data}
    for k,v in BASE_OPTS.items():
        if type(v)==bool and type(out[k])!=bool:
            raise ValidationError("请重新选择交付内容")
    if out["format"] not in ("tif","cog","none"):
        raise ValidationError("请选择 GeoTIFF、COG 或只导出质检")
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
    if (out["inputs"] or out["clouds"] or out["spots"] or out["xy_points"]) and not out["extras_ack"]:
        raise ValidationError("附加数据可能包含原始标签、采集时间或点位，请确认本次仅在本地保存")
    if out["check"] is not None and (not isinstance(out["check"],str)
            or not re.fullmatch("[a-f0-9]{32}",out["check"])):
        raise ValidationError("请选择同版 DEM 的检验记录")
    return out


def assets_for(books,opts):
    """No filename or input path from the browser. Exact verified inputs only."""
    records=[]
    seen=set()
    for book in books:
        images=book.snap["images"] if opts["inputs"] else []
        updated=(book.snap.get("camera_solution") or {}).get("updated",[])
        for i,img in enumerate(images):
            original=img.get("original") or img
            path=check_source(original)
            sha=book.state["input_hashes"].get(img["id"])
            if img.get("original"):
                if i>=len(updated) or updated[i].get("image_id")!=img["id"]:
                    raise ValidationError("缺少原始底片摘要映射，无法同时交付输入")
                sha=updated[i].get("input_sha256")
            if not isinstance(sha,str) or not re.fullmatch("[0-9a-f]{64}",sha):
                raise ValidationError("部分输入缺少独立摘要，取消输入附件后可导出成果")
            if sha in seen:
                continue
            suffix=path.suffix.lower()
            if suffix not in (".img",".cub",".tif",".tiff"):
                raise ValidationError("仅支持经核验的 IMG、CUB 与 TIFF 输入")
            seen.add(sha)
            records.append(dict(source=str(path),attrs=original["attrs"],size=path.stat().st_size,
                role="input",file=f"inputs/{len(seen):03}-{sha[:12]}{suffix}",sha256=sha,
                id=img["id"],product=safe(img.get("product_id")),run=book.rid))
        for step in book.state["completed"]:
            if step["id"] in book.invalid:
                continue
            if step["kind"]=="stereo" and opts["clouds"]:
                role,new="product","cloud"
            elif step["kind"]=="height_check" and opts["spots"]:
                role,new="spots","spots"
            else:
                continue
            source=next(f for f in step["files"] if f["role"]==role)
            file=production.artifact(production.directory(production.directory(book.path,"results"),step["id"]),source)
            if source["sha256"] in seen:
                continue
            seen.add(source["sha256"])
            records.append(dict(source=str(file),attrs=source["attrs"],size=source["size"],run=book.rid,
                role=new,file=f"inputs/{new}-{len(seen):03}-{source['sha256'][:12]}"+file.suffix,
                sha256=source["sha256"],id=step["id"]))
    for key,kind,label in (("inputs","input","输入影像"),("clouds","cloud","原始点云"),("spots","spots","逐点高差表")):
        if opts[key] and not any(r["role"]==kind for r in records):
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
        if not isinstance(data["version"],str) or not data["version"]:
            raise ValidationError("请先打开要交付的成果版本")
        root=views.books.get(tid,rid,data["version"])
        key=self.key=data["layer"]
        primary=root.layer(key)
        if primary["role"]!="product" or primary["kind"]=="stereo" or root.state["status"] in production.ACTIVE:
            raise ValidationError("请在运行结束或暂停后选取主产品")
        self.opts=opts=options(data["options"],primary)
        self.planar=None
        if opts["xy"]:
            check=planar_check.get(root,key,opts["xy"])
            self.planar=planar_data(check,opts["xy_points"])
        books=self.books=associated(views,root)
        current_check=None
        if opts["check"] is not None:
            current_check=next((a for a in checks(views,books) if a["id"]==opts["check"]),None)
            if not current_check:
                raise ValidationError("高程报告所验的 DEM 与本次依赖不一致")
            linked=views.books.get(tid,opts["check"])
            if linked.invalid or linked.state["hash"]!=current_check["version"]:
                raise ValidationError("所选检验已失效")
            books.append(linked)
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
        for group in groups:
            check_keys(group,("run","version","layers"))
            rid=group["run"]
            if not isinstance(rid,str) or rid not in indexes or rid in chosen:
                raise ValidationError("图层不属于此版本的来源")
            chosen.add(rid)
            i,book=indexes[rid]
            keys=group["layers"]
            if (book.version!=group["version"] or not isinstance(keys,list) or len(keys)>len(book.layers)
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
        self.sign=fingerprint([VERSION,[(b.rid,b.version) for b in books],str(self.directory),self.identity,
                               opts,key,self.records,self.assets,str(self.prefix)])
        self.description=dict(hash=self.sign,run=root.rid,layer=key,files=len(self.maps),assets=len(self.assets),
            asset_bytes=count,available_bytes=available,peak_bytes=projected,directory=str(self.directory),
            current=layer_info(root,key),broken=list(root.invalid),formats=opts,
            runs=[{"id":b.rid,"mode":b.snap["options"]["mode"]} for b in books],
            source_bytes=sum(e["layer"]["size"] for e in self.maps.values()))
        self.legend={k:list(v[1:]) for k,v in REASONS.items()}
        # Keep only the registered UI choices for a reopened dialog. Consent to
        # include attachments is per export, never reusable.
        self.choices=dict(version=root.version,layer=key,directory=str(self.directory),
                          title=primary["title"],options={**opts,"extras_ack":False},
                          groups=[dict(run=b.rid,version=b.version,layers=[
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
        return dict(maps=[dict(file=p,entry=e) for p,e in self.maps.items()],options=self.opts,qa=qa,legend=self.legend)
