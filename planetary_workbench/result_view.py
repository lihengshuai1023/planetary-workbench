"""Resolve task-bound layer requests, serving raw measurements and map tiles."""
from collections import OrderedDict
import json
import math
import os
from pathlib import Path
import select
import subprocess
import threading
import time

from .dependencies import child_environment
from .domain import ValidationError
from .result_index import Books
from .height_sampling import sampling, valid_diameter


class Reader:
    """One synchronous channel per child. The isolated child idles out after 60 s."""
    def __init__(self):
        self.lock=threading.Lock()
        self.child=None
        self.prefix=None

    def _close(self):
        p=self.child
        self.child=None
        if p:
            try:
                p.stdin.close()
                p.wait(timeout=1)
            except (OSError,subprocess.TimeoutExpired):
                if p.poll() is None:
                    p.kill()
                    p.wait()
            finally:
                p.stdout.close()

    def close(self):
        with self.lock:
            self._close()

    def _start(self,prefix):
        self._close()
        env=child_environment(prefix)
        env.update(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",
                   GDAL_NUM_THREADS="1",GDAL_CACHEMAX="96")
        script=Path(__file__).with_name("result_worker.py")
        self.child=subprocess.Popen([str(Path(prefix)/"bin"/"python"),"-I","-B",str(script)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,bufsize=0)
        self.prefix=prefix

    def run(self,prefix,req,seconds=45):
        encoded=json.dumps(req,allow_nan=False,separators=(",",":")).encode()+b"\n"
        if len(encoded)>32*1024**2:
            raise ValidationError("图层组合超出窗口读取预算，请减少来源")
        if not self.lock.acquire(timeout=seconds):
            raise ValidationError("其他成果仍在读取，请稍后再试")
        try:
            for attempt in (0,1):
                try:
                    if self.child is None or self.prefix!=prefix or self.child.poll() is not None:
                        self._start(prefix)
                    p=self.child
                    deadline=time.monotonic()+seconds
                    def receive(n):
                        buf=bytearray()
                        while len(buf)<n:
                            if not select.select([p.stdout],[],[],max(0,deadline-time.monotonic()))[0]:
                                raise TimeoutError()
                            data=os.read(p.stdout.fileno(),min(n-len(buf),1024**2))
                            if not data:
                                raise BrokenPipeError()
                            buf.extend(data)
                        return bytes(buf)
                    remaining=memoryview(encoded)
                    while remaining:
                        if not select.select([],[p.stdin],[],max(0,deadline-time.monotonic()))[1]:
                            raise TimeoutError()
                        remaining=remaining[os.write(p.stdin.fileno(),remaining[:4096]):]
                    n=int.from_bytes(receive(4),"big")
                    if not 1<n<=16*1024**2:
                        raise ValueError()
                    data=receive(n)
                    if data[:1]==b"P":
                        return data[1:]
                    if data[:1]==b"E":
                        raise ValidationError("成果查看 · "+data[1:].decode("utf8"))
                    return json.loads(data[1:])
                except ValidationError:
                    raise
                except TimeoutError as exc:
                    self._close()
                    raise ValidationError("读取超时，请缩小范围或减少所选图层") from exc
                except (OSError,ValueError) as exc:
                    self._close()
                    if attempt:
                        raise ValidationError("未能读取成果，请在基础配置中核验 GDAL、NumPy 和投影库") from exc
        finally:
            self.lock.release()


def check_keys(data,required=(),optional=()):
    if not isinstance(data,dict) or set(data)-set(required)-set(optional) or set(required)-set(data):
        raise ValidationError("图层请求无效，请重新选择成果")


def number(value,low,high,integer=False):
    if ((type(value) is not int if integer else type(value) not in (int,float)) or not low<=value<=high):
        raise ValidationError("坐标、采样或显示参数超出范围")
    return value


def point(value):
    if not isinstance(value,list) or len(value)!=2:
        raise ValidationError("请在成果上选择位置")
    return [number(v,-1.e7,1.e7) for v in value]


def compatible(a,b):
    if a["layer"]["type"]!=b["layer"]["type"] or a["layer"]["unit"]!=b["layer"]["unit"]:
        return False
    first,second=a["layer"],b["layer"]
    if first["type"]=="elevation":
        return True  # actual units and datum are verified on opening both DEMs
    if first["type"]=="image":
        return (first["unit"] in ("iof","radiance") and first["sensor"] in ("nac","shadowcam")
                and first["sensor"]==second["sensor"])
    return (first["type"] in ("count","metric","residual") and first["kind"]==second["kind"]
            and first["role"]==second["role"] and first["role"] not in ("weights","cloud_heights","cloud_counts"))


def _lunar_frame(grid):
    """Accept only the matching PROJ/WKT pair generated by the workbench."""
    from .production_grid import _projection, RADIUS
    if grid.get("radius_m")!=RADIUS:
        return False
    try:
        fields=dict(item.split("=",1) for item in grid["proj"].split() if "=" in item)
        lon=json.loads(fields["+lon_0"])
        lat=json.loads(fields.get("+lat_0") or fields["+lat_ts"])
        if not (-180<=lon<=180 and -90<=lat<=90):
            return False
        _,proj,wkt,_=_projection(lon,lat)
        return grid["proj"]==proj and grid.get("wkt")==wkt
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def comparison_grid(entry, other):
    """The grid is server-selected. Resampling never grants unit compatibility."""
    a,b=entry["grid"],other["grid"]
    cross=a["proj"]!=b["proj"]
    check_frame=cross or "wkt" in a or "wkt" in b
    if a["radius_m"]!=b["radius_m"] or check_frame and not (_lunar_frame(a) and _lunar_frame(b)):
        raise ValidationError("无法核对两幅成果的月球投影或参考半径，请选用同一月球基准的工作台成果。")
    numeric=compatible(entry,other)
    if not cross and all(a[k]==b[k] for k in ("width","height","extent","resolution_m","mask")):
        return {"numeric":numeric}
    # Labels, counts, flags, individual residuals and display values must not
    # become physical measurements by interpolation.
    numeric=numeric and entry["layer"]["type"] in ("elevation","image")
    if cross:
        return dict(numeric=numeric,alignment="projected_linear" if numeric else "projected_nearest")
    method="average" if a["resolution_m"]>b["resolution_m"] else "bilinear"
    return dict(numeric=numeric,alignment=method if numeric else "nearest")


def spot_limit(a,b,role):
    """Mean residual rasters can agree spatially without sharing reference points."""
    first,second=a.get("laser") or {},b.get("laser") or {}
    if not isinstance(first,dict) or not isinstance(second,dict):
        return "无法核对冻结点集，请选择同一版本。"
    external=first.get("kind")=="external"
    if external!=(second.get("kind")=="external"):
        return "外部点与激光光斑不属于同一点集，请选择相同来源。"
    if first.get("kind") and second.get("kind") and first["kind"]!=second["kind"]:
        return "两版的点集来源不同，请选择同一冻结点集。"
    opts=a.get("options") or {},b.get("options") or {}
    if any(not isinstance(o,dict) or o.get("purpose",first.get("purpose"))!=first.get("purpose")
           or o.get("external",False) is not external for o in opts):
        return "点集来源或用途与冻结参数不符，无法逐点比较。"
    if external:
        script="height_external.py"
        version=(a.get("algorithm") or {}).get(script)
        if (not version or version!=(b.get("algorithm") or {}).get(script)
                or first.get("purpose")!="check" or
                any(o.get("diameter_m")!=0 for o in opts)):
            return "外部检核点的冻结或取样方式无法核对，请选择同一版本。"
    if (first.get("purpose") not in ("tune","check")
            or first.get("purpose")!=second.get("purpose")):
        return "调参组与终检组不能混合比较，请选相同用途。"
    # 仅对照点借用 tune 存储位。旧版普通分组没有这一标志，不从点数或表名推断。
    only=first.get("comparison_only",False)
    if (type(only) is not bool or only is not second.get("comparison_only",False)
            or only and (external or first["purpose"]!="tune")):
        return "两版的仅作高程对照标记不一致或无效，请核对冻结分组。"
    keys=("collection","reviewed","source","sha256","frame","orbit_version","n","orbits")
    if any(not first.get(k) or first[k]!=second.get(k) for k in keys):
        return "点集或观测分组不同，请选同一冻结点集。"
    if not all(valid_diameter(o.get("diameter_m")) for o in opts):
        return "光斑取样直径缺失或无效，无法逐点比较。"
    if opts[0]["diameter_m"]!=opts[1]["diameter_m"]:
        return "光斑取样直径不同，不能直接比较高差。"
    if role=="above" and opts[0].get("alert_m")!=opts[1].get("alert_m"):
        return "逐点高差提示值不同，不能直接比较超限数。"
    script="height_residuals.py"
    version=a.get("algorithm",{}).get(script)
    if not version or version!=b.get("algorithm",{}).get(script):
        return "检核点取样算法版本不同，请用同一版本检验。"
    return None


def mosaic_probe(snap, values):
    """Decode only verified contributor bands. Counts alone cannot recover identity."""
    layers={q["band"]:q["value"] for q in values if q["role"]=="contributors"}
    if not layers:
        return None
    from .result_index import mosaic_name
    images=snap["images"]
    blend=snap["options"]["blend"]
    count=next((q["value"] for q in values if q["role"]=="count"),None)
    product=next((q["value"] for q in values if q["role"]=="product"),None)
    bands=(len(images)+14)//15
    if product is None and not count and all(x is None for x in layers.values()):
        return dict(blend=blend,available=0,inputs=[])
    if (set(layers)!=set(range(1,bands+1)) or blend not in ("mean","first") or product is None
            or not count or not 1<=count<=len(images) or int(count)!=count or any(
                v is None or not 0<=v<1<<min(15,len(images)-15*(b-1)) or int(v)!=v
                for b,v in layers.items())):
        raise ValidationError("该像元的镶嵌来源与覆盖记录不完整")
    slots=[i for i in range(len(images)) if int(layers[i//15+1])&(1<<(i%15))]
    if len(slots)!=(count if blend=="mean" else 1):
        raise ValidationError("该像元的贡献景数与镶嵌方式不一致")
    return dict(blend=blend,available=int(count),
                inputs=[dict(index=i+1,label=mosaic_name(i,images[i]),weight=1/len(slots)) for i in slots])


class ResultView:
    def __init__(self,production):
        self.production=production
        self.books=Books(production)
        from .result_issues import IssueStore
        self.issues=IssueStore(self)
        from .production_delivery import Delivery
        self.delivery=Delivery(self)
        self.reader=Reader()
        self.analysis=Reader()
        self.cache=OrderedDict()
        self.comparison_results=OrderedDict()
        self.guard=threading.Lock()
        self.bytes=0
        self.env=None
        self.env_time=0.

    def close(self):
        self.delivery.close()
        self.reader.close()
        self.analysis.close()
        self.issues.close()
        with self.guard:
            self.cache.clear()
            self.comparison_results.clear()
            self.bytes=0
            self.env=None

    def prefix(self):
        if not self.env or time.monotonic()-self.env_time>60:
            self.env=self.production.dependencies.report().get("selected_prefix")
            self.env_time=time.monotonic()
        if not self.env:
            raise ValidationError("请在基础配置中选择带有 GDAL 的处理环境")
        return self.env

    def context(self,book,layer,profile=False,band=1):
        roles=("source","fill","edit_index","edit_review","support","risk","risks","fallback","count","valid_pairs","observations","tone_shift","tone_guard","tone_initial","tone_review",
               "source_review","source_signal","alternative_source",
               "partner","seam_code","seam_shift","seam_gradient","illumination","sun_margin","visibility")
        records={}
        direct=()
        if layer["kind"]=="dem" and layer["role"]=="product":
            direct=next(st["dependencies"] for st in book.snap["steps"] if st["id"]==layer["step"])
        subset=None
        if layer["kind"]=="dom_fusion" and layer["role"] in ("coarse","baseline"):
            # The winner and the frequency weights may have changed. Do not
            # attribute the finished display's contributions to the old view.
            subset={"count","observations","registration",
                    "coarse_source" if layer["role"]=="coarse" else "source"}
        for key,a in book.layers.items():
            if subset and a["role"] not in subset:
                continue
            if not profile and a["role"]=="contributors" and a["step"]==layer["step"]:
                for i in range(1,a["bands"]+1):
                    if key!=layer["id"] or i!=band:
                        records[key+"."+str(i)]=book.entry(key,i)
                continue
            support=a["step"] in direct and a["kind"]=="stereo" and a["role"] in ("direct_count","ray_error")
            if (a["step"]!=layer["step"] and not support) or a["grid"]!=layer["grid"] or a["id"]==layer["id"]:
                continue
            if profile and a["role"] not in roles and a["role"]!="coarse_source" and not support:
                continue
            if a["role"] in ("weights","cloud_heights","cloud_counts"):
                for i in range(a["bands"]):
                    records[key+"."+str(i+1)]=book.entry(key,i+1)
            else:
                records[a["role"]]=book.entry(key)
        return records

    def _tile(self,book,args,req):
        scale=number(args["scale"],1,512,True)
        g=req["entry"]["grid"]
        if scale&(scale-1) or scale>2**max(0,math.ceil(math.log2(max(g["width"],g["height"])/256))):
            raise ValidationError("缩放级别无效")
        tile=point(args["tile"])
        for v in tile:
            number(v,0,511,True)
        low,high=point_range(args["range"])
        palette=args["palette"]
        if palette not in ("grey","terrain","risk","heat","aspect","change","codes"):
            raise ValidationError("请选择有效配色")
        req.update(scale=scale,tile=tile,palette=palette,range=[low,high],
                   azimuth=number(args.get("azimuth",315),0,360),sun=number(args.get("sun",45),0,90))
        if req["mode"] not in ("values","shade","slope","aspect","difference","changes","seams","switches","issues","mapped"):
            raise ValidationError("未知的显示方式")
        if req["mode"] in ("shade","slope","aspect") and req["entry"]["layer"]["type"]!="elevation":
            raise ValidationError("请先选择米制 DEM")
        if req["mode"]=="issues":
            index=self.issues.get(book,args["layer"],args.get("token"))
            req.update(action="overlay",work=index["work"],issue_bit=number(args.get("issue_bit",0),0,2**24-1,True))
        key=(book.tid,book.rid,json.dumps(args,allow_nan=False,sort_keys=True))
        with self.guard:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        data=self.reader.run(self.prefix(),req,seconds=90)
        book.verify()
        book.file(args["layer"])
        with self.guard:
            if key not in self.cache:
                self.bytes+=len(data)
                self.cache[key]=data
            while self.bytes>40*1024**2 or len(self.cache)>512:
                self.bytes-=len(self.cache.popitem(last=False)[1])
        return data

    def request(self,tid,rid,action,data):
        if action in ("quality","rematch_origin","series_read","series_save","series_compare"):
            from . import result_review
            return result_review.request(self,tid,rid,action,data)
        if action=="control_near":
            from . import result_control
            return result_control.request(self,tid,rid,data)
        if action=="pair_window":
            from . import result_pair_window
            return result_pair_window.request(self,tid,rid,data)
        if action in ("source_pair","source_window"):
            from . import result_sources
            handler = result_sources.window if action=="source_window" else result_sources.request
            return handler(self,tid,rid,data)
        if action.startswith("xy_"):
            from . import planar_check
            return planar_check.request(self,tid,rid,action[3:],data)
        if action.startswith("delivery_"):
            return self.delivery.request(tid,rid,action.removeprefix("delivery_"),data)
        if action=="downstream":
            from . import production_refresh
            check_keys(data,("hash",),("overview",))
            if data.get("overview") is True:
                from . import refresh_overview
                return refresh_overview.choices(self.production,tid,rid,data["hash"])
            if "overview" in data:
                raise ValidationError("请重新打开关联更新清单")
            return production_refresh.choices(self.production,tid,rid,data["hash"])
        if action=="layers":
            check_keys(data)
            return self.books.get(tid,rid).description()
        if action in ("issues","issue_page"):
            check_keys(data,("version","layer"),("bounds",) if action=="issues" else ("token","page","point","gap_id","review","sort"))
            if not isinstance(data["version"],str) or not data["version"]:
                raise ValidationError("缺少运行版本")
            book=self.books.get(tid,rid,data["version"])
            book.layer(data["layer"])
            token=(self.issues.ensure(book,data["layer"],data.get("bounds")) if action=="issues" else data.get("token"))
            return self.issues.page(book,data["layer"],token,data)
        params={"tile":(("scale","tile","range","palette"),("mode","azimuth","sun","peer","token","issue_bit","flag_mask","flag_overlay")),
                "flag_seek":(("flag_mask","reverse"),("cursor",)),
                "inspect":((),()),"probe":(("point",),("peer",)),"profile":(("points",),("limit",)),
                "mesh":((),("bounds",)),"contours":(("interval",),("bounds",)),
                "compare":(("peer",),())}
        if action not in params:
            raise ValidationError("未知成果查看操作")
        required,optional=params[action]
        check_keys(data,("version","layer",*required),("band",*optional))
        if not isinstance(data["version"],str) or not data["version"]:
            raise ValidationError("缺少成果版本")
        book=self.books.get(tid,rid,data["version"])
        key=data["layer"]
        entry=book.entry(key,data.get("band",1),mask=True)
        layer=entry["layer"]
        req=dict(action=action,entry=entry,mode=data.get("mode","values"))
        if (action=="inspect" and layer.get("kind")=="height_check" and layer.get("role")=="absolute"
                and entry["grid"]["width"]*entry["grid"]["height"]>4*1024**2):
            # A sparse check can cover a very large DEM. Open only the small,
            # registered residual table, never a user-supplied path or the laser DB.
            step=layer["step"]
            files=book.steps[step]["files"]
            if any(f.get("role")=="spots" and type(f.get("size")) is int and 0<f["size"]<=16*1024**2 for f in files):
                try:
                    entry["spot_table"]=book.spot_table(step)
                except (ValidationError,OSError):
                    pass  # This auxiliary table must not prevent viewing a valid map.
        if "flag_mask" in data or "flag_overlay" in data:
            if layer["type"]!="flags" or req["mode"]!="values":
                raise ValidationError("请先选择带标记的成果图层")
            mask=number(data.get("flag_mask",0),0,2**32-1,True)
            known=0
            for code in layer["bits"]:
                known|=int(code)
            if mask & ~known or type(data.get("flag_overlay",False)) is not bool:
                raise ValidationError("复查标记不在本图层的图例中，请重新选择")
            req.update(flag_mask=mask,flag_overlay=data.get("flag_overlay",False))
        if action=="flag_seek":
            reverse=data["reverse"]
            if type(reverse) is not bool:
                raise ValidationError("请指定查找方向")
            n=entry["grid"]["width"]*entry["grid"]["height"]
            req.update(reverse=reverse,cursor=number(data.get("cursor",n-1 if reverse else 0),0,n-1,True))
        peer=None
        if action=="compare" or (action=="probe" and "peer" in data) or req["mode"] in ("difference","changes","seams","switches","mapped"):
            other=data.get("peer")
            check_keys(other,("run","version","layer"),("band",))
            if not isinstance(other["run"],str) or not isinstance(other["version"],str):
                raise ValidationError("请指定第二个成果版本")
            peer=self.books.get(tid,other["run"],other["version"])
            b=peer.entry(other["layer"],other.get("band",1),mask=True)
            req.update(peer=b,**comparison_grid(entry,b))
            if req["mode"]=="mapped" and not req.get("alignment","").startswith("projected_"):
                raise ValidationError("仅跨投影对照需要转换显示网格")
            if req.get("alignment") and req["mode"] in ("seams","switches"):
                raise ValidationError("接缝和来源变化只能在原始同网格逐格核对")
            # Residual tables include pixel addresses. An aligned coverage
            # preview cannot establish a point-by-point comparison.
            if (action=="compare" and req.get("alignment") and
                    all(item["kind"]=="height_check" and item["role"]=="product" for item in (layer,b["layer"]))):
                req.update(numeric=False,spot_warning="两版 DEM 网格不同，仅比较有检验值的范围，未做同点对照。请选择同一网格的检验记录。")
            if req["numeric"] and layer["kind"]=="height_check":
                reason=spot_limit(book.snap,peer.snap,layer["role"])
                from_snapshot=False
                if not reason:
                    for edition,info in ((book,layer),(peer,b["layer"])):
                        step=edition.steps.get(info["step"],{})
                        report=(step.get("result") or {}).get("validation")
                        how=sampling(edition.snap["options"],report)
                        if how["sampling_source"]=="conflict":
                            reason="检验报告的取样直径或取样点数与冻结方案不符，无法逐点比较。"
                            break
                        from_snapshot|=how["sampling_source"]=="snapshot"
                        if not book.snap["laser"].get("comparison_only"):
                            continue
                        # 全部缺测仍可核对两版的得失，不把它当作有精度证据。
                        if (not isinstance(report,dict) or report.get("purpose")!="tune" or
                                report.get("status") not in ("tuning","not_evaluated")):
                            reason="检验记录与仅作高程对照标记不符，请核对两版用途。"
                            break
                if reason:
                    req.update(numeric=False,spot_warning=reason)
                elif action=="compare" and layer["role"]=="product":
                    proof=book.snap["laser"]
                    req["spots"]=dict(n=proof["n"],orbits=proof["orbits"],purpose=proof["purpose"],
                                      comparison_only=proof.get("comparison_only",False),
                                      external=proof.get("kind")=="external",
                                      diameter=book.snap["options"]["diameter_m"],
                                      sampling_source="snapshot" if from_snapshot else "matched",
                                      tables=[book.spot_table(layer["step"]),peer.spot_table(b["layer"]["step"])])
            if not req.get("alignment") and (action=="compare" or req["mode"] in ("seams","switches")):
                sources=[]
                for edition,info in ((book,layer),(peer,b["layer"])):
                    if info["kind"]!="dom_fusion" or info["role"] not in ("product","baseline","coarse","unadjusted"):
                        break
                    role="coarse_source" if info["role"]=="coarse" else "source"
                    ref=info["step"]+"/"+role
                    if ref not in edition.layers:
                        break
                    src=edition.entry(ref)
                    # An integer label is local to that display run. Compare
                    # only product identities recovered from this same run.
                    table=edition.steps[info["step"]]["result"]["display"]["sources"]
                    who={}
                    for image in table:
                        n=image["id"]
                        sensor=image.get("series","").split("-")[0]
                        product=image.get("product")
                        if type(n) is not int or not 1<=n<=64 or str(n) in who:
                            raise ValidationError("成果主来源表的编号重复或越界")
                        if not isinstance(product,str) or not product or sensor not in ("nac","shadowcam"):
                            continue
                        who[str(n)]=[sensor,product]
                    src["identities"]=who
                    sources.append(src)
                if len(sources)==2:
                    req["seams"]=sources
                elif req["mode"] in ("seams","switches"):
                    raise ValidationError("接缝对照需要两幅同网格的 DOM 显示图及各自的主来源")
            if req["mode"]=="difference" and not req["numeric"]:
                raise ValidationError(req.get("spot_warning") or "定量差分需要相同物理量、单位和基准，显示图只能目视对比")
        if action=="probe":
            req.update(point=point(data["point"]),context=self.context(book,layer,band=entry["band"]))
        elif action=="profile":
            if not isinstance(data["points"],list) or not 2<=len(data["points"])<=128:
                raise ValidationError("剖面请选 2–128 个位置")
            req.update(points=[point(p) for p in data["points"]],limit=number(data.get("limit",1024),256,4096,True),
                       context=self.context(book,layer,True))
        elif action in ("mesh","contours"):
            from .result_issues import scope
            if layer["type"]!="elevation":
                raise ValidationError("请先在左侧选择 DEM 高程图层")
            req.update(window=scope(entry["grid"],data.get("bounds")))
            if action=="contours":
                req.update(interval=number(data["interval"],.01,10000))
            if layer["role"]=="product":
                req["context"]={k:v for k,v in self.context(book,layer,True).items() if k in ("source","fill")}
        elif action=="tile":
            result=self._tile(book,data,req)
            if peer:
                self._verify_peer(data,req,book,peer)
            return result
        wide=action=="compare"
        result=(self.analysis if wide else self.reader).run(self.prefix(),req,seconds=600 if req.get("spots") else 240 if wide else 45)
        if action=="inspect" and layer["role"]=="contributors":
            result.update(bits=layer["bits"],bit_counts=layer["bit_counts"])
        if action=="probe" and layer["kind"]=="mosaic" and result["inside"]:
            result["mosaic"]=mosaic_probe(book.snap,result["values"])
        book.verify()
        book.file(key)
        if peer:
            self._verify_peer(data,req,book,peer)
        return result

    @staticmethod
    def _verify_peer(data,req,book,peer):
        peer.verify()
        peer.file(data["peer"]["layer"])
        for edition,source in zip((book,peer),req.get("seams",())):
            edition.file(source["layer"]["id"])


def point_range(values):
    if not isinstance(values,list) or len(values)!=2:
        raise ValidationError("请指定显示范围")
    lo,hi=[number(v,-1e28,1e28) for v in values]
    if not lo<hi:
        raise ValidationError("显示上限应大于下限")
    return lo,hi

