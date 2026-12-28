"""Bind terrain-guided proposals to proven camera / terrain / orthophoto triplets."""
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import tempfile

from . import camera_native as native, control_edges as edges, control_measurements as cm, control_parallel
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production import ACTIVE, artifact, digest, document, invalid_steps, read_status, snapshot_for
from .production_inputs import check_source

WORKER=Path(__file__).with_name("ground_match.py")
GRADIENT=WORKER.with_name("ground_gradient.py")
REVISIT=WORKER.with_name("ground_revisit.py")
DEFAULTS=dict(methods=["rootsift","phase"],features=2200,ratio=.8,search=120,correlation=.56,peak_gap=.085,
              consistency=.9,residual=2.5,drift=8.,spacing=32,stride=4,block=512,seed=0,minimum=5,maximum=300,
              roundtrip_px=.25,ground_px=.5,holdout="check")


def signature(opts):
    """Unchanged methods retain the exact signature of existing network caches."""
    if "gradient" in opts.get("methods",()):
        return fingerprint([digest(WORKER),digest(GRADIENT)])
    return digest(WORKER)


def options(raw):
    if not isinstance(raw,dict) or set(raw)-DEFAULTS.keys()-{"gradient_search"}:
        raise ValidationError("请核对地形辅助匹配设置")
    cfg={**DEFAULTS,**raw}
    methods=cfg["methods"]
    if (not isinstance(methods,list) or not all(k in ("rootsift","kaze","phase","gradient") for k in methods)
            or len(set(methods))!=len(methods)):
        raise ValidationError("请选择有效的影像特征算法")
    if "gradient" in methods:
        radius=cfg.setdefault("gradient_search",32)
        if type(radius) is not int or not 6<=radius<=128:
            raise ValidationError("方向梯度搜索上限请填 6–128 的整数，实际搜索不超过总搜索半径")
    elif "gradient_search" in raw:
        raise ValidationError("请先勾选方向梯度匹配，再设置它的搜索范围")
    for k,lo,hi,label in [
            ("features",500,6000,"每窗特征"),("ratio",.3,.95,"近邻比"),("search",4,384,"搜索半径"),
            ("correlation",.2,.99,"最小相关"),("peak_gap",.005,.8,"主次峰差"),
            ("consistency",.05,3,"往返误差"),("residual",.1,25,"局部平移偏差"),("drift",.1,64,"窗间平移差"),
            ("spacing",8,256,"点间距"),("stride",0,20,"空间留出间隔"),("block",256,2048,"留出格大小"),
            ("seed",0,1000000,"留出格偏移"),("minimum",3,100,"每对至少拟合点"),("maximum",8,1000,"每对拟合点上限"),
            ("roundtrip_px",.001,1.,"相机往返上限"),("ground_px",.01,2.,"地面往返上限")]:
        if (type(cfg[k]) not in ((int,) if type(DEFAULTS[k]) is int else (int,float)) or
                not lo<=cfg[k]<=hi):
            raise ValidationError(f"{label} 请填 {lo}–{hi}"+(" 的整数" if type(DEFAULTS[k]) is int else ""))
    if cfg["holdout"] not in ("tune","check","both"):
        raise ValidationError("请选择留出用途 · 调参、终检或按空间分开")
    if cfg["stride"] in (1,2) or cfg["minimum"]>cfg["maximum"]:
        raise ValidationError("留出间隔选 0 或 3–20，每对最低点数不能超过上限")
    return cfg


def partition(grid,opts):
    """Raster-order assignment over the entire grid, independent of valid data.

    Solving each pair, skipping a tile, or changing the detector must never
    move a reserved cell into another group. A period of adjacent rows gives
    all column offsets without a table proportional to the raster dimensions.
    """
    step=opts["block"]
    cols=(grid["width"]+step-1)//step
    rows=(grid["height"]+step-1)//step
    per=opts["stride"]
    offsets=[0]
    for j in range(per):
        first=-(2*j+opts["seed"])%per
        offsets.append(offsets[-1]+(cols+per-1-first)//per)
    eligible=offsets[-1]*(rows//per)+offsets[rows%per] if per else 0
    tune=(eligible+1)//2 if opts["holdout"]=="both" else eligible if opts["holdout"]=="tune" else 0
    return dict(cols=cols,rows=rows,offsets=offsets,fit=cols*rows-eligible,
                tune=tune,check=eligible-tune)


def craters(text,views,grid):
    """MatchCrater uses detector-edge pixels; stored map positions verify the affine."""
    if text=="":
        return {}
    if not isinstance(text,str) or len(text.encode())>3*1024**2:
        raise ValidationError("匹配提名请使用 3 MiB 以内的 UTF-8 CSV")
    keys={Path(v["path"]).name:i for i,v in enumerate(views)}
    if len(keys)!=len(views):
        raise ValidationError("正射影像文件名重复，无法识别提名")
    fields=["left","right","id_diameter_bin_px","x1_px","y1_px","x2_px","y2_px","map_x1","map_y1","map_x2","map_y2"]
    result=defaultdict(list)
    rows=csv.DictReader(io.StringIO(text.lstrip("\ufeff")),strict=True)
    res=grid["resolution_m"]
    try:
        if rows.fieldnames!=fields:
            raise ValidationError("请选择命令库 MatchCrater 输出的 matches.csv")
        for i,r in enumerate(rows):
            if i>=20000 or None in r or None in r.values():
                raise ValidationError("CSV 列数有误或超过两万个候选")
            a,b=keys[r["left"]],keys[r["right"]]
            if a==b:
                raise ValidationError("同一景不能与自身配对")
            pts=[]
            for j in ("1","2"):
                x,y=float(r["x"+j+"_px"]),float(r["y"+j+"_px"])
                px,py=float(r["map_x"+j]),float(r["map_y"+j])
                check=(grid["extent"][0]+x*res,grid["extent"][3]-y*res)
                if not (0<=x<grid["width"] and 0<=y<grid["height"] and
                        math.dist((px,py),check)<=max(.00001,.001*res)):
                    raise ValidationError("候选像素和地图位置与本次正射格网不符")
                pts.append([x-.5,y-.5])
            result[f"{min(a,b)}-{max(a,b)}"].append(pts if a<b else pts[::-1])
    except (csv.Error,KeyError,TypeError,ValueError,OverflowError) as exc:
        if isinstance(exc,ValidationError):
            raise
        raise ValidationError(f"第 {rows.line_num} 行提名无法对应所选正射图，请检查文件名和位置") from exc
    return dict(result)


def _source(service,task,ident,images):
    if not isinstance(ident,str):
        raise ValidationError("请从运行与成果中选择同一次正射运行")
    folder=service.production._run(task["id"],ident)
    state=read_status(folder)
    snap=snapshot_for(folder,state)
    if state["status"] in ACTIVE or snap["options"]["mode"] not in ("ortho","dom"):
        raise ValidationError("请先完成参考 DEM 逐景正射")
    return _bindings(folder,state,snap,invalid_steps(folder,state,snap),images)


def _bindings(folder,state,snap,issues,images,*,only=None):
    """Resolve camera/ortho/terrain from the production steps, including ASP corrections."""
    done={r["id"]:r for r in state["completed"]}
    def record(step):
        if step not in done or step in issues:
            raise ValidationError("相机、正射图或地形缺失或已变化，请核验原运行")
        file=next(f for f in done[step]["files"] if f["role"]=="product")
        path=artifact(folder/"results"/step,file)
        return dict(path=str(path),sha256=file["sha256"],attrs=file["attrs"],step=step)
    steps={q["id"]:q for q in snap["steps"]}
    available={}
    for k in done:
        item=steps[k]
        if item["kind"]!="ortho" or k in issues or (only is not None and k not in only):
            continue
        camera,terrain=item["dependencies"]
        if (steps[camera]["kind"]!="camera" or steps[terrain]["kind"]!="reference" or
                steps[camera]["index"]!=item["index"]):
            raise ValidationError("正射所用相机或地形来源不完整")
        cam=record(camera)
        if snap.get("camera_solution"):
            ref=snap["camera_solution"]["updated"][item["index"]]
            if ref.get("correction")=="asp_translation":
                cam["translation_m"]=ref["adjustment"]["translation_m"]
                cam["adjustment_sha256"]=ref["adjustment"]["sha256"]
        available[cam["path"]]=(cam,record(k),record(terrain),snap["images"][item["index"]].get("sensor"))
    if any(i["path"] not in available for i in images):
        raise ValidationError("仅可选择这次正射运行中同时有相机 CUB 和正射图的景，请从运行与成果重新带入")
    cam,views,terrain,sensors=map(list,zip(*(available[i["path"]] for i in images)))
    if any(r!=terrain[0] for r in terrain):
        raise ValidationError("正射运行未使用同一份地形")
    grid=snap["grids"]["output"]
    return dict(run=state["id"],run_sha256=state["hash"],camera=cam,ortho=views,terrain=terrain[0],sensors=sensors,
                grid={k:grid[k] for k in ("extent","resolution_m","width","height","proj")},
                previous=(snap.get("camera_solution") or {}).get("binding"),region_sha256=fingerprint(snap["region"]))


def _optics(runtime,request,tag):
    root=runtime.work
    (root/"optical.json").unlink(missing_ok=True)
    atomic_json(root/"measure.json",request)
    directional="views" in request and "gradient" in request["options"]["methods"]
    worker=GRADIENT if directional else WORKER
    if "revisit" in request:
        if not directional or request["revisit"]!=digest(REVISIT):
            raise ValidationError("加密提名方法已变化，请重新预览补试")
        worker=REVISIT
    runtime.run([str(runtime.prefix/"bin/python"),"-I","-B",str(worker)],tag,timeout=2400)
    path=root/"optical.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size>12*1024**2:
        raise ValidationError("匹配候选缺失或超限")
    return json.loads(path.read_text())


def plan(service,task,body,images,connections):
    if not isinstance(body,dict) or set(body)-{"run","hints","options","detections","parallel"}:
        raise ValidationError("请核对构网所用的正射版本")
    parallel=control_parallel.limit(body.get("parallel",1))
    source=_source(service,task,body.get("run"),images)
    opts=options(body.get("options",{}))
    hints=craters(body.get("hints",""),source["ortho"],source["grid"])
    detections=body.get("detections")
    if detections is not None:
        from .control_craters import prepare
        source["catalogues"],report=prepare(service,task["id"],detections,source,images,opts["search"],
                                             bool(hints or opts["methods"]))
    elif not hints and not opts["methods"]:
        raise ValidationError("请选择纹理提名方法、两景以上检测表或 MatchCrater 候选")
    cfg=native.describe_runtime(service.environment(),tools=())
    with tempfile.TemporaryDirectory(prefix="mapped-") as tmp:
        support=_optics(native.Runtime(Path(tmp),cfg),dict(run=source["run"],ortho=source["ortho"],options=opts),"support")
    count=len(images)
    evidence={(p["left"],p["right"]):p for p in support.pop("pairs")}
    if len(support["frames"])!=count or len(evidence)!=math.comb(count,2):
        raise ValidationError("未取得全部正射图的共同采样范围")
    sensors=source["sensors"]
    for frame,sensor in zip(support["frames"],sensors):
        frame["sensor"]=sensor
    explicit=edges.rules(connections,count)
    nominated={tuple(map(int,k.split("-"))) for k in hints}
    # An empty sample is inconclusive. Manual nomination and positive
    # co-coverage are kept separately from measured graph connections.
    explicit["links"]=[list(v) for v in sorted({tuple(p) for p in explicit["links"]}|nominated)]
    eligible = None
    if explicit["mode"]=="bypass" and not opts["methods"]:
        catalogues = source.get("catalogues", {}).get("rows", {})
        eligible = nominated | {(a,b) for a,b in evidence if str(a) in catalogues and str(b) in catalogues}
    schedule=edges.schedule(count,explicit,{},support=evidence,sensors=sensors,
                            edge_limit=25000//opts["minimum"], eligible=eligible)
    if not schedule["count"]:
        raise ValidationError("未采到共同有效像素，请手动指定薄弱连接或改为优先重叠")
    support["cross"]=sum(1 for p in schedule["pairs"] if p["cross"] and p["planned"])
    support["textured"]=sum(1 for p in schedule["pairs"] if p["common_texture"] and p["planned"])
    max_n=min(25000//max(1,schedule["count"]),opts["maximum"])
    if max_n<opts["minimum"]:
        raise ValidationError("单网最多预留 25000 个拟合点，请缩小匹配范围或降低每对最低点数")
    opts["maximum"]=max_n
    split=partition(source["grid"],opts)
    schedule.update(max_matches=max_n,guided=dict(run=source["run"],options=opts,partition=split,support=support,
                    changed=source["region_sha256"]!=fingerprint(task.get("region")),
                    resolution_m=source["grid"]["resolution_m"],hints=sum(map(len,hints.values()))))
    if parallel>1:
        schedule["guided"]["parallel"]=parallel
    if detections is not None:
        included=set(map(int,source["catalogues"]["rows"]))
        count=sum(a in included and b in included for a,b in edges.planned(schedule))
        if not count:
            raise ValidationError("所选检测表没有共同的计划像对，请补充检测表或手动添加相应像对")
        schedule["guided"]["craters"]=dict(report,pairs=count)
    return schedule,dict(source,options=dict(opts,row_offsets=split["offsets"]),hints=hints,runtime=cfg,algorithm=signature(opts))


def _points(runtime,source,images,records,advance):
    """Each end has its own measured XY, its own push-broom camera and round trip."""
    lookup=defaultdict(list)
    for edge_key,pair in records.items():
        for row in pair["points"]:
            row["native"]=[None,None]
            for side,i in enumerate(edge_key):
                lookup[i].append((row,side))
    opts=source["options"]
    for i,refs in sorted(lookup.items()):
        advance(i)
        camera=images[i]
        path=check_source(camera)
        copy=not str(path).isascii()
        if copy:
            path=runtime.work/f"scene-{i}.cub"
            native.private_copy(camera,path,runtime.poll)
        try:
            shift=(source["camera"][i] if "camera" in source else {}).get("translation_m",(0.,0.,0.))
            xyz=[[x-d for x,d in zip(r["xyz"][j],shift,strict=True)] for r,j in refs]
            rows=runtime.query(path,xyz,f"ground-{i}","checked_xyz",read_only=True)
            for (row,j),value in zip(refs,rows,strict=True):
                if not value:
                    continue
                x,y,metres,pixels=value
                if (0<=x<=camera["width"]-1 and 0<=y<=camera["height"]-1 and
                        0<=metres<=source["grid"]["resolution_m"]*opts["ground_px"] and
                        0<=pixels<=opts["roundtrip_px"]):
                    row["native"][j]=value
        finally:
            if copy:
                path.unlink(missing_ok=True)


def _enough(fit,opts):
    if len(fit)<opts["minimum"]:
        return False
    for k in ("a","b"):
        # Two-dimensional support, evaluated only on the fit subset.
        points=[r[k] for r in fit]
        first=points[0]
        last=max(points,key=lambda p:math.dist(p,first))
        dx,dy=last[0]-first[0],last[1]-first[1]
        area=max(abs((x-first[0])*dy-(y-first[1])*dx) for x,y in points)
        if area<opts["spacing"]**2:
            return False
    return True


def _records(raw,source,results,run_id,*,inherited=None):
    from . import control_inheritance
    net=dict(images=raw["images"],run_id=run_id)
    tracks={} if inherited is None else inherited
    occupied=cm._reserved(tracks)
    original=set(tracks)
    protected={code for code,t in tracks.items() if control_inheritance.protected(t)}
    # A small subpixel shift must not revive a disabled pixel or allow
    # a new fit track to reuse a held observation. Never snap coordinates.
    pixels=defaultdict(set)
    for position,code in occupied.items():
        pixels[cm.native_pixel(*position)].add(code)
    conflicts=[]
    for edge in raw["schedule"]["pairs"]:
        ids=edge["left"],edge["right"]
        if ids not in results:
            continue
        item=results[ids]
        rejected=Counter(item["rejected"])
        accepted=[]
        local=set()
        local_pixels={}
        for row in item["points"]:
            if None in row["native"]:
                rejected["camera"]+=1
                continue
            endpoints={(i,*v[:2]) for i,v in zip(ids,row["native"])}
            # Same measured native pixel in the same exposure can extend a
            # track. Never merge nearby positions, mix holdouts, or weld two
            # established tracks together on the strength of one new edge.
            existing={occupied[p] for p in endpoints if p in occupied}
            cells={cm.native_pixel(*p) for p in endpoints}
            if any(local_pixels.get(k,row["purpose"])!=row["purpose"] for k in cells):
                rejected["reserved_pixel"]+=1
                continue
            if not endpoints.isdisjoint(local):
                rejected["duplicate"]+=1
                continue
            if pixels:
                nearby={k for p in cells for k in pixels.get(p,())
                        if k not in existing and (k in protected or tracks[k]["purpose"]!=row["purpose"])}
                if nearby:
                    rejected["reserved_pixel"]+=1
                    control_inheritance.conflict(conflicts,"reserved_pixel",nearby|existing,ids,row)
                    continue
            use=next(iter(existing),None)
            if use is not None:
                t=tracks[use]
                conflict=None
                if len(existing)>1 or any(m["index"] in ids and (m["index"],*m["initial"]) not in endpoints
                                          for m in t["measures"]):
                    conflict="track_conflict"
                elif row["purpose"]!=t["purpose"]:
                    conflict="holdout_conflict"
                elif use in protected:
                    conflict="reviewed"
                elif list(ids) in t["links"]:
                    rejected["duplicate"]+=1
                    continue
                if conflict:
                    rejected[conflict]+=1
                    if not original.isdisjoint(existing):
                        control_inheritance.conflict(conflicts,conflict,existing,ids,row)
                    continue
            local.update(endpoints)
            local_pixels.update(dict.fromkeys(cells,row["purpose"]))
            accepted.append((row,use))
        fit=[r for r,_ in accepted if r["purpose"]=="fit"]
        if not _enough(fit,source["options"]):
            rejected["weak_edge"]+=len(fit)
            accepted=[(r,c) for r,c in accepted if r["purpose"]!="fit"]
            fit=[]
        # Only after validating the whole edge do we commit new measures
        # and extend existing tracks. Keep evidence tied to its original pair.
        counts=Counter()
        for i,(row,use) in enumerate(accepted):
            code=use or f"G{ids[0]+1:02d}_{ids[1]+1:02d}_{i+1:04d}"
            evidence=dict(row,scenes=list(ids))
            if use is None:
                # Densified edge ordinals can repeat an old held-out point ID.
                # Never reassign an existing track, even with identical coords.
                if code in tracks:
                    code="G"+fingerprint([run_id,list(ids),i])[:20]
                    if code in tracks:
                        raise ValidationError("补试产生重复同名点编号，未发布该版本")
                tracks[code]=dict(track_id=code,kind="tie",purpose=row["purpose"],locked=False,
                                 measures=[],links=[],reference=ids[0],window=row["window"],
                                 method=row["method"],origin=source["run_sha256"],evidence=evidence)
                if row.get("spatial_cells") is not None and source["options"]["stride"]:
                    tracks[code]["spatial_role"]=row["purpose"]
            else:
                tracks[code].setdefault("edge_evidence",[]).append(evidence)
            t=tracks[code]
            t["links"].append(list(ids))
            for index,value in zip(ids,row["native"]):
                key=index,*value[:2]
                if key not in occupied:
                    occupied[key]=code
                    pixels[cm.native_pixel(*key)].add(code)
                    t["measures"].append(cm.measure(net,code,index,*value[:2],"guided"))
            counts[row["method"]]+=1
        if item.get("revisit"):
            edge["revisit"]=item["revisit"]
        if item.get("craters"):
            edge["craters"]=item["craters"]
        edge.update(measured=len(fit),held=len(accepted)-len(fit),
                    tune=sum(r["purpose"]=="tune" for r,_ in accepted),
                    check=sum(r["purpose"]=="check" for r,_ in accepted),proposed=item["proposed"],
                    accepted_methods=dict(counts),rejected=dict(rejected),failure=item.get("failure"))
    for t in tracks.values():
        t["measures"].sort(key=lambda m:m["index"])
        t["links"].sort()
    cm._reserved(tracks)
    if inherited is not None:
        raw["supplement_conflicts"]=conflicts
        raw["schedule"]["supplement"].update(conflicts=len(conflicts),
            additional_tracks=len(tracks)-len(original))
    raw["overrides"]=tracks
    summary=raw["schedule"]["guided"]
    occupied_cells={p:set() for p in ("fit","tune","check")}
    for track in tracks.values():
        for ev in (track.get("evidence",{}),*track.get("edge_evidence",[])):
            occupied_cells[track["purpose"]].update(map(tuple,ev.get("spatial_cells") or []))
    all_cells=set().union(*occupied_cells.values())
    if len(all_cells)!=sum(map(len,occupied_cells.values())):
        raise ValidationError("拟合、调参与终检的空间格有交叉，请重新分组构建")
    summary.update(spatial_counts={k:len(v) for k,v in occupied_cells.items()},
                   tune=sum(t["purpose"]=="tune" for t in tracks.values()),
                   multi_view=sum(len(t["measures"])>2 for t in tracks.values()),
                   fit=sum(t["purpose"]=="fit" for t in tracks.values()),check=sum(t["purpose"]=="check" for t in tracks.values()),
                   source=source["run_sha256"],previous=source["previous"],terrain=source["terrain"]["sha256"],
                   ortho=[i["sha256"] for i in source["ortho"]],algorithm=source["algorithm"])
    raw["algorithm"]="地形辅助构网 · 逐景反投影与原像往返核验"
    return tracks


def _reuse(cache,path,key,verified=None):
    if not cache or not Path(cache).is_dir() or Path(cache).is_symlink():
        return None
    file=Path(cache)/path.name
    try:
        if verified is not None and (file.name not in verified or file.is_symlink() or
                                     digest(file)!=verified[file.name]):
            return None
        record=document(file)
        if record["key"]==key and record["sha256"]==fingerprint(record["payload"]):
            return record["payload"]
    except (OSError,KeyError,TypeError,ValidationError):
        pass
    return None


def _match_pairs(run, cache, sources, source, runtime, pair_ids, revisit,
                 parallel, poll, advance, observe):
    """Reuse and commit complete pair records before native projection."""
    catalogues=source.get("catalogues")
    hits=[]
    records={}
    requests={}
    for a,b in pair_ids:
        poll()
        tag=f"pair-{a}-{b}"
        request=dict(run=source["run"],options=source["options"],terrain=source["terrain"],
                     views=[source["ortho"][i] for i in (a,b)],hints=source["hints"].get(f"{a}-{b}",[]))
        if catalogues and all(str(i) in catalogues["rows"] for i in (a,b)):
            request["craters"]=dict(settings=catalogues["settings"],algorithm=catalogues["algorithm"],
                                    tables=[catalogues["rows"][str(i)] for i in (a,b)])
        if (a,b) in revisit:
            request["revisit"]=source["revisit_algorithm"]
        key=fingerprint([request,source["algorithm"],source["runtime"]])
        path=cache/(tag+".json")
        for prior,verified in sources:
            record=_reuse(prior,path,key,verified)
            if record is not None:
                hits.append(str(prior/path.name))
                atomic_json(path,dict(key=key,sha256=fingerprint(record),payload=record))
                records[a,b]=record
                break
        else:
            requests[a,b]=tag,request,path,key

    def evaluate(pair, check):
        tag,request,_,_=requests[pair]
        try:
            if parallel==1:
                return _optics(runtime,request,tag)
            # Every child writes fixed names (measure.json, optical.json,
            # stdout, stderr). Only the native-camera stage uses the bridge.
            with tempfile.TemporaryDirectory(dir=runtime.work,prefix=tag+"-") as folder:
                child=native.Runtime(Path(folder),runtime.config,check)
                return _optics(child,request,tag)
        except ValidationError as exc:
            return dict(points=[],proposed={},rejected={},failure=str(exc)[:500])

    def commit(pair,record):
        _,_,path,key=requests[pair]
        if "failure" not in record:
            atomic_json(path,dict(key=key,sha256=fingerprint(record),payload=record))
        records[pair]=record

    def announce(active):
        if observe:
            observe(len(hits),len(active))
        if not active:
            return
        label="并行匹配" if len(active)>1 else "共同地形匹配"
        if len(active)==1 and parallel>1 and len(pair_ids)-len(records)>1:
            label+="（按当前资源顺序执行）"
        tags=["第 "+str(a+1)+"、"+str(b+1)+" 景"+(" 加密" if (a,b) in revisit else "") for a,b in active]
        advance(len(records),f"{label} · 已处理 {len(records)} / {len(pair_ids)} 对 · "+" ｜ ".join(tags))

    control_parallel.schedule(run.parents[2],requests,parallel,evaluate,commit,poll,announce)
    announce([])
    ordered={p:records[p] for p in pair_ids}
    failed=[list(p) for p in pair_ids if "failure" in ordered[p]]
    return ordered,hits,failed


def solve(run,plan,work,raw,sources,poll,advance,observe=None):
    source=plan["guided"]
    if signature(source["options"])!=source["algorithm"]:
        raise ValidationError("地形辅助匹配算法已变化，请重新构建")
    catalogues=source.get("catalogues")
    if catalogues:
        from .control_craters import LINKER
        if digest(LINKER)!=catalogues["algorithm"]:
            raise ValidationError("撞击坑提名算法已更新，请重新预览并构建")
    for actual,ref in zip(plan["images"],source["camera"],strict=True):
        if actual["sha256"]!=ref["sha256"] or actual["path"]!=ref["path"]:
            raise ValidationError("正射所依赖的原相机版本有变动，请重做正射")
    others=[source["terrain"],*source["ortho"]]
    if catalogues:
        others.extend(catalogues.get("previous",[]))
    for item in others:
        if digest(check_source(item),poll)!=item["sha256"]:
            raise ValidationError("共同地形、正射图或检测底图内容变化，请检查来源")
    runtime=native.Runtime(work,source["runtime"],poll)
    runtime.build()
    schedule=raw["schedule"]=plan["schedule"]
    pair_ids=[tuple(pair) for pair in edges.planned(schedule)]
    for img,info in zip(raw["images"],plan["images"]):
        img.update(info,camera_version=source["previous"])
    supplement=schedule.get("supplement",{})
    inherited=None
    from . import control_inheritance
    if supplement.get("inherit"):
        inherited=control_inheritance.reopen(run,plan,raw["images"])
        attempt=set(map(tuple,control_inheritance.attempts(supplement)))
        pair_ids=[p for p in pair_ids if p in attempt]
        if not pair_ids or len(pair_ids)!=len(attempt):
            raise ValidationError("补试像对与确认范围不符")
    revisit={(p["left"],p["right"]) for p in schedule["pairs"] if p.get("denser")}
    if revisit and (source.get("revisit_algorithm")!=digest(REVISIT)
                    or "gradient" not in source["options"]["methods"]):
        raise ValidationError("加密提名算法或来源已变化，请重新预览地形辅助构网")
    cache=run/"cache"
    cache.mkdir(mode=0o700,exist_ok=True)
    if cache.is_symlink():
        raise ValidationError("控制网缓存目录无效")
    records,hits,failed=_match_pairs(run,cache,sources,source,runtime,pair_ids,revisit,
        schedule["guided"].get("parallel",1),poll,advance,observe)
    reused=len(hits)
    if len(failed)==len(pair_ids):
        raise ValidationError("全部正射匹配失败 · "+next(iter(records.values()))["failure"])
    if hits:
        from .data_inventory import record_use
        record_use(run.parents[2],hits,plan["task_id"])
    _points(runtime,source,raw["images"],records,
            lambda i:advance(len(pair_ids)+i,f"核验第 {i+1} 景原像投影与射线"))
    _records(raw,source,records,run.name,inherited=inherited)
    if catalogues:
        others.extend(catalogues.get("previous",[]))
    for item in others:
        check_source(item)
    raw["reused"]=dict(images=0,pairs=reused)
    # A supplementary run may have attempted none of the failed parent edges.
    # Successful retries clear their own failure in _records, never their peers'.
    return control_inheritance.failures(schedule)
