"""Task-local review links. Never take a product path or a reported statistic from the client."""
import json

from . import production
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .height_sampling import sampling
from .result_view import check_keys, comparison_grid

MAX_PEERS=12
SERIES_SCHEMA="comparison-common-and-pairs-v1"


def rematch_origin(views,book):
    """Traverse only frozen same-grid terrain edits, stopping at the last measured version."""
    seen=set()
    while "rework" in book.snap:
        if book.rid in seen:
            raise ValidationError("局部返工记录出现循环，请检查来源版本")
        seen.add(book.rid)
        link=book.snap["rework"]["source"]
        parent=views.books.get(book.tid,link["id"])
        if (parent.state["hash"]!=link["hash"] or parent.state["status"]!="succeeded"
                or parent.invalid or parent.snap["options"]["mode"]!="terrain_fusion"
                or any(parent.snap.get(k)!=book.snap.get(k)
                       for k in ("grids","camera_solution","groups","upstream","additional_parents"))
                or fingerprint(parent.steps.get("merged"))!=link["reports"].get("merged")):
            raise ValidationError("父版地形、相机或像对已变化，不能沿用当前范围")
        book=parent
    if (not seen or not book.snap.get("groups") or
            any("review-"+g["id"] not in book.steps for g in book.snap["groups"])):
        raise ValidationError("未找到保留逐对量测的原融合版，请核对上游成果")
    book.file("merged/product")
    return dict(run=book.rid,hash=book.state["hash"],version=book.version,edits=len(seen))


def quality(views,book,steps=None,*,discovered=None):
    from . import delivery_plan, planar_check
    from .result_report import guarded_height,height_peak,height_decision,height_layer_conflict,height_reference_issue,height_tendency
    # Resolve by frozen file, layer and plan hash. A later local edit never
    # inherits even the last successful inspection of another version.
    xy=[]
    unavailable_xy=[]
    incomplete=set()
    for x in book.layers.values():
        if (x["role"]!="product" or steps is not None and x["step"] not in steps
                or not planar_check.eligible(x)):
            continue
        try:
            index,skipped=planar_check.history_index(book,x["id"])
        except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError):
            index,skipped=[],None
        for info in index:
            try:
                r=planar_check.get(book,x["id"],info["id"])
                level=r["evidence"]
                if level=="external_samples" and (not r.get("source_version") or r.get("purpose")!="check"
                                                  or r.get("reasons")!=[]):
                    level="dependent"
                row=dict(id=r["id"],step=x["step"],label=x["step_title"],date=r["created"][:10],
                         status=level,n=r["stats"]["n"],total=r["stats"]["total"],
                         rmse=r["stats"]["radial"].get("rmse"))
                if steps is not None:
                    row.update(purpose=r.get("purpose"),sample_target=r.get("meets_sample_target"),
                               target_m=r.get("target_m"))
                xy.append(row)
            except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError):
                skipped+=1
        if skipped is None or skipped:
            incomplete.add(x["step"])
            unavailable_xy.append(dict(step=x["step"],label=x["step_title"],count=skipped))
    z=[]
    unavailable=[]
    def skip(item):
        incomplete.add(item["step"])
        if steps is None:
            unavailable.append(dict(step=item["step"],id=item["id"]))
    elevations=steps is None or any(book.steps[s]["kind"]=="dem" for s in steps)
    # Peer diagnostics may already have discovered this parent's frozen
    # checks in one task-local pass. All per-record checks still run here.
    records=()
    if elevations:
        records=delivery_plan.checks(views,[book]) if discovered is None else discovered
    for info in records:
        if discovered is not None and info.get("parent")!=book.rid:
            continue
        if steps is not None and info["step"] not in steps:
            continue
        try:
            parent=views.books.get(book.tid,info["id"])
            if (parent.invalid or parent.state["hash"]!=info["version"] or parent.state["status"]!="succeeded"
                    or fingerprint(parent.state["completed"])!=info["record"]):
                skip(info)
                continue
            report=parent.steps["residuals"]["result"]["validation"]
            v=report["layers"][0]
            stats=v.get("stats") or {}
            row=dict(**info,n=v["valid"],total=v["count"],rmse=stats.get("rmse"))
            snap=getattr(parent,"snap",{})
            how=sampling(snap.get("options"),report)
            if how["sampling_source"]=="conflict":
                skip(info)
                continue
            row.update(how)
            laser=snap.get("laser")
            reviewed=guarded_height(report,laser,snap.get("options"),snap.get("validation"))
            if reviewed is not report:
                row.update(status=reviewed["status"],target_note=reviewed["related"][-1])
            report=reviewed
            conflict=height_layer_conflict(v,report,laser)
            row.update(orbits=None if conflict else stats.get("orbits"),external=isinstance(report.get("external"),dict))
            if conflict:
                incomplete.add(info["step"])
                row.update(rmse=None,stats_conflict=True)
                if steps is None:
                    row["label"]+=" · 点数或分组与统计不一致"
            elif peak:=height_peak(v):
                row["peak"]=peak
                if tendency:=height_tendency(report,laser=laser):
                    row["tendency"]=tendency
            if (v.get("role")!="product" or v.get("sha256")!=book.layer(info["step"]+"/product")["sha256"]
                    or (not conflict and v["valid"] and type(stats.get("n")) is not int)):
                skip(info)
                continue
            if steps is not None:
                row.update(sample_target=height_decision(report,laser),target_m=report.get("target_m"),
                           repeated=report.get("repeated"),related=report.get("related"),
                           external_independent=(report.get("external") or {}).get("independent"))
                if row["status"]=="external_samples" and (note:=height_reference_issue(report)):
                    row["target_note"]=note
            z.append(row)
        except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError):
            skip(info)
    book.verify()
    result=dict(version=book.version,vertical=z,planar=xy)
    if steps is not None:
        result["incomplete"]=sorted(incomplete)
    else:
        if unavailable:
            result["unavailable_vertical"]=unavailable
        if unavailable_xy:
            result["unavailable_planar"]=unavailable_xy
    return result


def _basis(book,layer,aligned):
    """Version evidence only. Never use a whole-image vote as a common-sample value."""
    snap=book.snap
    camera=snap.get("camera_solution") or {}
    components=(camera.get("components") or
                [dict(binding=b) for b in snap.get("ortho_bindings",[])] or [camera])
    refs=[]
    for component in components:
        binding=component.get("binding") or snap.get("binding") or snap["options"].get("control_network")
        if binding:
            refs.append({k:binding.get(k) for k in ("id","run_id","version","solution_sha256")}|
                        {"network_sha256":component.get("network_sha256") or binding.get("network_sha256")})
    data=dict(run=book.rid,cameras=refs,weighting=None,weight_sha256=None)
    if layer["kind"]!="dem" or layer["role"] not in ("product","stereo"):
        return data,None
    step=layer.get("step") or layer["id"].partition("/")[0]
    fusion=book.steps[step].get("result",{}).get("fusion") or {}
    config=fusion.get("weighting") or {}
    key=step+"/weights"
    groups=snap.get("groups",[])
    if config:
        data["weighting"]={k:config.get(k) for k in ("mode","enabled","prior","version")}
    pairs=fusion.get("pairs",[])
    if not groups or len(groups)!=len(pairs) or key not in book.layers:
        return data,None
    if any(g["id"]!=v.get("id") or v.get("band")!=i or g.get("sensor") not in ("nac","shadowcam")
           for i,(g,v) in enumerate(zip(groups,pairs),1)):
        return data,None
    if not config and not snap["options"].get("weighting"):
        data["weighting"]=dict(mode="baseline")
    if aligned or book.layers[key]["bands"]!=len(pairs) or book.layers[key]["grid"]!=layer["grid"]:
        return data,None
    data["weight_sha256"]=book.layers[key]["sha256"]
    return data,dict(entry=book.entry(key),sensors=[g["sensor"] for g in groups])


def _fill_record(book,layer):
    """Only a registered mask from this exact DEM can describe its fills."""
    if layer["type"]!="elevation":
        return None
    kind,role=layer["kind"],layer["role"]
    if kind=="reference":
        return dict(kind="reference")
    if (kind=="dem" and role in ("nac","shadowcam","stereo") or
            kind=="terrain_pair" and role=="product"):
        return dict(kind="stereo")
    key=layer["id"].partition("/")[0]+"/fill"
    mask=book.layers.get(key)
    if (kind=="dem" and role=="product" and mask and mask["kind"]=="dem" and
            mask["role"]=="fill" and mask["bands"]==1 and mask["grid"]==layer["grid"]):
        return dict(kind="mask",entry=book.entry(key))
    return dict(kind="unknown")


def _resolve(views,book,base,peers):
    if not isinstance(peers,list) or not 1<=len(peers)<=MAX_PEERS:
        raise ValidationError(f"每组对照请选择 1–{MAX_PEERS} 个版本")
    seen={(book.rid,base["layer"]["id"],base["band"])}
    groups=[]
    entries=[]
    for item in peers:
        check_keys(item,("run","version","layer","band","sha256"))
        if not all(isinstance(item[k],str) and item[k] for k in ("run","version","layer","sha256")):
            raise ValidationError("请重新选择对照图层")
        other=views.books.get(book.tid,item["run"],item["version"])
        entry=other.entry(item["layer"],item["band"],mask=True)
        identity=other.rid,item["layer"],item["band"]
        if entry["layer"]["sha256"]!=item["sha256"] or identity in seen:
            raise ValidationError("对照图层重复或文件已变化，请移除后重选")
        seen.add(identity)
        align=comparison_grid(base,entry)
        if not align["numeric"] or "height_check" in (base["layer"]["kind"],entry["layer"]["kind"]):
            raise ValidationError("仅可对比同物理量的定量图层，检核数据请单独作同点对照")
        groups.append(dict(peer=entry,**align))
        entries.append(other)
    return groups,entries


class Series:
    """The viewer and exports use the same registered layers and sampling rules."""
    def __init__(self,views,book,base,peers):
        groups,entries=_resolve(views,book,base,peers)
        self.files={}
        self.versions=[]
        weights=[]
        fills=[]
        for source,item in zip([book,*entries],[dict(peer=base),*groups]):
            entry=item["peer"]
            layer=entry["layer"]
            basis,stack=_basis(source,layer,bool(item.get("alignment")))
            basis.update(version=source.version,layer=layer["id"],sha256=layer["sha256"],
                         unit=layer["unit"],band=entry["band"],alignment=item.get("alignment","native"))
            self.versions.append(basis)
            weights.append(stack)
            evidence=_fill_record(source,layer)
            fills.append(evidence)
            if evidence:
                basis["fill_record"]=evidence["kind"]
                if evidence["kind"]=="mask":
                    record=evidence["entry"]["layer"]
                    basis["fill_sha256"]=record["sha256"]
                    self.files[source.rid,record["id"]]=source
            self.files[source.rid,layer["id"]]=source
            if stack:
                self.files[source.rid,stack["entry"]["layer"]["id"]]=source
        self.inputs=dict(action="series",entry=base,groups=groups,weights=weights,fills=fills)

    def verify(self,poll=lambda:None,*,already_checked=None):
        for (rid,key),source in self.files.items():
            poll()
            source.verify()
            if already_checked is not None and rid not in already_checked:
                source.file(key,full=True,poll=poll)
            else:
                source.file(key)

    def identity(self):
        # Include the actual mask and weight files as well as visible layers.
        # No local paths or raw source metadata are written to the pin file.
        return fingerprint([SERIES_SCHEMA,self.versions,[
            [rid,key,src.state["hash"],src.state["status"],getattr(src,"records",{}).get(key,{}).get("attrs")]
            for (rid,key),src in self.files.items()]])

    def report(self,stats):
        from .result_report import run_adjustment,safe,subset
        weights=stats["weights"]
        if (len(stats["results"])+1!=len(self.versions) or len(weights["contributions"])!=len(self.versions)
                or not 0<=weights["cells"]<=stats["common"]<=stats["area"]
                or any(row["common"]!=stats["common"] for row in stats["results"])):
            raise ValidationError("共同样本数量或版本不一致，请重新核对对照组")
        out=dict(versions=safe(self.versions),area=stats["area"],common=stats["common"],
                    results=[subset(t,"bias rmse mae min max higher lower") for t in stats["results"]],
                    weights=dict(cells=weights["cells"],contributions=[
                        subset(t,"nac shadowcam nac_delta_vs_a shadowcam_delta_vs_a") if t else None
                        for t in weights["contributions"]]))
        # Add the human-facing method to the report only. This does not change
        # sample identity or invalidate a saved group on an earlier release.
        from .stereo_trial import METHODS
        for version in out["versions"]:
            source=self.files[version["run"],version["layer"]]
            opts=source.snap.get("options",{})
            local=run_adjustment(source)
            if local:
                version["cameras"]=[local]
            method=opts.get("matching")
            if (opts.get("mode") in ("dem","stereo_dom") and not opts.get("pairs")
                    and not opts.get("trial") and isinstance(method,str) and method in METHODS):
                version["matching"]=method
        if "pairs" in stats:
            n=stats["anchor_area"]
            if n<stats["area"] or len(stats["pairs"])!=len(stats["results"]):
                raise ValidationError("逐版对照的主图范围或版本数量不符")
            out.update(anchor_area=n,pairs=[])
            counts="area common lost gained neither unassessed outside_b unsupported"
            metrics="bias rmse mae min max higher lower"
            for row in stats["pairs"]:
                if (any(type(row[k]) is not int or row[k]<0 for k in counts.split()) or
                        row["area"]+row["unassessed"]!=n or row["common"]<stats["common"] or
                        row["outside_b"]+row["unsupported"]!=row["unassessed"] or
                        sum(row[k] for k in ("common","lost","gained","neither"))!=row["area"]):
                    raise ValidationError("逐版对照的新增、失去、共同和不可评估格数不符")
                item=subset(row,counts+" "+metrics)
                item["sites"]={k:subset(v,"row column point") for k,v in row["sites"].items()
                               if k in ("lost","gained","neither","unassessed","lola_a","lola_b")}
                if row.get("peak"):
                    item["peak"]=subset(row["peak"],"row column point delta")
                if "unfilled" in row:
                    if not 0<=row["unfilled"]["common"]<=row["common"]:
                        raise ValidationError("排除补缺后的共同格数与版本对照不符")
                    item["unfilled"]=subset(row["unfilled"],"common "+metrics)
                    item["sources"]={k:subset(row["sources"][k],"unfilled interpolation lola reviewed mixed reference unknown")
                                     for k in ("a","b","gained","lost")}
                out["pairs"].append(item)
        return out


def _saved(book,layer,band,*,record=False):
    key=fingerprint([book.version,layer,band])
    path=book.path/("comparison-"+key+".json")
    if path.is_symlink():
        raise ValidationError("对照记录路径异常，请核对任务目录")
    if not path.exists():
        return dict(peers=[]) if record else []
    doc=production.document(path)
    if (not isinstance(doc,dict) or doc.get("key")!=key or not isinstance(doc.get("peers"),list)
            or fingerprint(doc["peers"])!=doc.get("digest")):
        raise ValidationError("对照记录已变化，请重新保存")
    return doc if record else doc["peers"]


def _remember(views,tid,series,sample):
    """Only server-computed summaries can be attached to a saved selection."""
    key=tid,series.identity()
    raw=json.dumps(sample,ensure_ascii=False,allow_nan=False).encode()
    if len(raw)>1024*1024:
        return
    with views.guard:
        cache=views.comparison_results
        cache[key]=raw
        cache.move_to_end(key)
        while len(cache)>8:
            cache.popitem(last=False)


def _restore(views,book,entry,doc):
    answer=dict(peers=doc["peers"])
    if "sample" not in doc:
        return answer  # Earlier files only stored the layer references.
    try:
        sample=doc["sample"]
        if (sample["schema"]!=SERIES_SCHEMA or
                fingerprint([doc["key"],doc["digest"],sample])!=doc["sample_digest"]):
            raise ValidationError("统计版本或摘要有变化")
        series=Series(views,book,entry,doc["peers"])
        if sample["identity"]!=series.identity():
            raise ValidationError("运行状态、样本或支撑图有变化")
        series.verify()
        report=series.report(sample["stats"])
        _remember(views,book.tid,series,sample)
        answer.update(result=dict(sample["stats"],versions=report["versions"]),calculated=sample["calculated"])
    except (OSError,KeyError,TypeError,ValueError,AttributeError,IndexError):
        answer["stale"]=True
    return answer


def delivery_series(views,book,primary,selected=None):
    """Look up one saved group by digest. Peer files never become attachments."""
    options=[]
    unavailable=0
    for layer in book.layers.values():
        if (layer["step"]!=primary["step"] or layer["kind"]=="height_check"
                or layer["bands"]!=1 or layer["role"]=="weights"):
            continue
        key=layer["id"]
        chosen=False
        try:
            peers=_saved(book,key,1)
            if not peers:
                continue
            token=fingerprint([book.version,key,1,peers])
            if selected and selected!=token:
                continue
            chosen=bool(selected)
            series=Series(views,book,book.entry(key,1,mask=True),peers)
            if any(src.state["status"] in production.ACTIVE for src in series.files.values()):
                raise ValidationError("对照组中有版本正在运行，请等完成后再导出")
            if selected:
                return series
            options.append(dict(id=token,layer=key,title=layer["title"],count=len(peers)+1,
                                runs=[v["run"][:8] for v in series.versions]))
        except (KeyError,ValueError,TypeError,OSError,IndexError,AttributeError) as exc:
            if chosen and isinstance(exc,ValidationError):
                raise
            unavailable+=1
    if selected:
        raise ValidationError("保存的对照组或原文件已变化，请重新保存并打开交付面板")
    return dict(items=options,unavailable=unavailable)


def request(views,tid,rid,action,data):
    if action=="quality":
        check_keys(data,("hash",),("assessment","screening"))
        if "screening" in data and "assessment" in data:
            raise ValidationError("请选择成图诊断或逐点核对其中一项。")
        book=views.books.get(tid,rid)
        if not data["hash"] or book.state["hash"]!=data["hash"]:
            raise ValidationError("运行版本已改变，请重新打开")
        if "screening" in data:
            from .result_assessment import screening
            return screening(views,book,data["screening"])
        if "assessment" in data:
            from .result_assessment import assess
            return assess(views,book,data["assessment"])
        return quality(views,book)
    if action=="rematch_origin":
        check_keys(data,("version",))
        if not data["version"]:
            raise ValidationError("请先重新打开成果")
        return rematch_origin(views,views.books.get(tid,rid,data["version"]))
    check_keys(data,("version","layer","band"),() if action=="series_read" else ("peers",))
    if not data["version"]:
        raise ValidationError("请选择冻结版本")
    book=views.books.get(tid,rid,data["version"])
    entry=book.entry(data["layer"],data["band"],mask=True)
    if action=="series_read":
        return _restore(views,book,entry,_saved(book,data["layer"],data["band"],record=True))
    peers=data.get("peers")
    if action=="series_compare":
        series=Series(views,book,entry,peers)
        result=views.analysis.run(views.prefix(),series.inputs,seconds=240)
        series.verify()
        report=series.report(result)
        stamp=production.now()
        _remember(views,tid,series,dict(schema=SERIES_SCHEMA,identity=series.identity(),stats=result,calculated=stamp))
        return dict(result,versions=report["versions"],calculated=stamp)
    key=fingerprint([book.version,data["layer"],data["band"]])
    doc=dict(key=key,peers=peers,digest=fingerprint(peers))
    series=Series(views,book,entry,peers) if peers!=[] else None
    if series:
        with views.guard:
            raw=views.comparison_results.get((tid,series.identity()))
        if raw:
            doc["sample"]=json.loads(raw)
            doc["sample_digest"]=fingerprint([key,doc["digest"],doc["sample"]])
    path=book.path/("comparison-"+key+".json")
    if path.is_symlink():
        raise ValidationError("对照记录路径异常，请核对任务目录")
    try:
        # This short lock is also held by task deletion and other review edits.
        with production.locked(book.path.parent.parent/"horizontal.lock"):
            views.production.store.get_task(tid)
            book.verify()
            if series:
                series.verify()
            atomic_json(path,doc)
    except BlockingIOError as e:
        raise ValidationError("任务正在清理或写入检验记录，请稍后重试") from e
    return dict(peers=peers,calculated=doc.get("sample",{}).get("calculated"))
