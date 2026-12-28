"""Bounded downloads for ODE GDS point CSVs, PDS orbit metadata and PGDA.

GDS estimates are frame based. The multi-GB PGDA tables are
separate, explicitly selected products and always use validated byte ranges.
"""
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

from .auditstate import atomic_json,fingerprint
from .domain import ValidationError
from .download_manifest import request
from .laser_geometry import Area,boxes,expanded,split,MAX_TILES
from .production import digest,document,directory

GDS="https://oderest.rsl.wustl.edu/livegds/"
PDS="https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/index/"
NAIF="https://naif.jpl.nasa.gov/pub/naif/pds/data/lro-l-spice-6-v1.0/lrosp_1000/extras/orbnum/"
PGDA="https://pgda.gsfc.nasa.gov/data/LOLA_20mpp/LDEM_{}S_ADJ.XYZI"
RESULT=re.compile(r"https://oderest[.]rsl[.]wustl[.]edu/output/[0-9Tt]+/LolaRDR_[A-Za-z0-9._-]+_pts_csv[.](csv|lbl)",re.I)
MAX_COUNT=140000
POLAR_COUNT=25000
MAX_RESULT=96*1024**2
PART=8*1024**2
MAX_RETRIES=2
INDEX_BYTES=48*1024**2
RESERVE=512*1024**2


def space(cache,additional):
    if shutil.disk_usage(cache).free<additional+RESERVE:
        raise ValidationError(f"磁盘空间不足，请先释放空间，预计需空余至少 {(additional+RESERVE)/1e9:.2f} GB")


def _pause(job,attempt):
    for _ in range(5*(attempt+1)):
        job.check()
        time.sleep(.1)


def _http(url,job,limit,*,byte_range=None,sink=None,expect=None,method="GET"):
    # All callers generate an official URL locally, including validated
    # GDS outputs. Redirects (even within a different NASA site) are refused.
    job.check()
    headers={"Accept-Encoding":"identity"}
    if byte_range is not None:
        a,b=byte_range
        headers["Range"]=f"bytes={a}-{b}"
        if expect and expect.get("modified"):
            headers["If-Unmodified-Since"]=expect["modified"]
    with request(url,method=method,headers=headers,timeout=65) as res:
        if res.status!=(206 if byte_range is not None else 200) or res.geturl()!=url:
            raise ValidationError("服务未按要求分段传输或变更了下载地址，已停止读取")
        head=res.headers
        if head.get("Content-Encoding","identity").lower()!="identity":
            raise ValidationError("服务器返回压缩数据，无法核对分段，请重试")
        length=int(head.get("Content-Length","-1"))
        if length>limit:
            raise ValidationError("官方响应超出本次文件大小范围，请缩小研究区或刷新来源")
        if byte_range is not None:
            matches=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",head.get("Content-Range",""))
            if not matches or tuple(map(int,matches.groups()[:2]))!=(a,b) or length!=b-a+1:
                raise ValidationError("远端数据范围不完整，已停止本段并保留已核验的分段")
            total=int(matches[3])
        else:
            total=length
        version=dict(bytes=total,etag=head.get("ETag"),modified=head.get("Last-Modified"))
        if expect and expect!=version:
            raise ValidationError("下载期间来源版本已变化，请重新估算，避免混用不同版本")
        charged=getattr(job,"limit",None) is not None and not (url.startswith(GDS) or url==NAIF)
        if charged and length>job.limit:
            raise ValidationError("实际文件超过剩余下载预算，请调整预算后重试，已完成的分片会复用")
        result=bytearray()
        n=0
        if method!="HEAD":
            while True:
                job.check()
                max_read=min(256*1024,limit-n+1)
                if charged and job.limit<=0:
                    if n==length:
                        break
                    raise ValidationError("达到下载预算，已停止接收，请调整后重试")
                block=res.read(min(max_read,job.limit) if charged else max_read)
                if charged:
                    job.limit-=len(block)
                if not block:
                    break
                n+=len(block)
                if n>limit:
                    raise ValidationError("响应超过允许大小，已停止读取")
                if sink is None:
                    result.extend(block)
                else:
                    sink.write(block)
            if length>=0 and n!=length:
                raise ConnectionError("服务器提前结束传输")
        return bytes(result),version


def fetch(url,job,limit,**kwargs):
    for attempt in range(MAX_RETRIES+1):
        try:
            return _http(url,job,limit,**kwargs)
        except InterruptedError:
            raise
        except (OSError,http.client.HTTPException) as exc:
            if (attempt>=MAX_RETRIES or kwargs.get("sink") is not None or
                    isinstance(exc,HTTPError) and exc.code not in (408,429,500,502,503,504)):
                raise ValidationError(f"无法取得 LOLA 资料，请检查网络后重试。{exc}") from exc
            _pause(job,attempt)


def _slow_query(error):
    cause=error.__cause__
    return (isinstance(cause,TimeoutError) or isinstance(cause,HTTPError) and cause.code in (408,504)
            or isinstance(getattr(cause,"reason",None),TimeoutError))


def gds(box,mode,job):
    w,s,e,n=box
    params=dict(query="lolardr",output="JSON",minlat=f"{s:.8f}",maxlat=f"{n:.8f}",
                westernlon=f"{w:.8f}",easternlon=f"{e:.8f}",results=mode)
    url=GDS+"?"+urlencode(params)
    raw,_=fetch(url,job,1024**2)
    try:
        out=json.loads(raw)["GDSResults"]
        state=out.get("StateSummary",{})
        if out["Status"]!="Success" or state.get("State","Finished")!="Finished":
            note=state.get("StatusNote") or out.get("Error") or out["Status"]
            raise ValidationError(f"ODE 未能完成本片查询，请缩小范围或稍后重试。{str(note)[:280]}")
        actual=out["QuerySummary"]
        if (actual["query"].lower()!="lolardr" or actual["results"].lower()!=mode
                or any(not abs(float(actual[k])-float(params[k]))<=1e-7 for k in
                       ("westernlon","easternlon","minlat","maxlat"))):
            raise ValidationError("ODE 返回的经纬度或查询类型与本片不一致，请重新查询")
        count=int(out["Count"])
        if count<0 or count>10**11:
            raise ValueError()
        item=dict(query=url,count=count,at=actual.get("query_end_time"))
        if mode=="p" and count:
            files=out["ResultFiles"]["ResultFile"]
            urls={};stems=set()
            for f in files:
                link=f["URL"]
                match=RESULT.fullmatch(link)
                if (not match or ".." in link or not 0<=int(f["SizeKB"])<=MAX_RESULT//1024
                        or match[1].lower() in urls):
                    raise ValidationError("ODE 结果文件地址、数量或大小异常，已停止下载")
                urls[match[1].lower()]=link
                stems.add(link[:-4])
            if set(urls)!={"csv","lbl"} or len(stems)!=1:
                raise ValidationError("缺少 ODE 光斑点表或对应的标签文件")
            item["urls"]=urls
        return item
    except (AttributeError,TypeError,KeyError,ValueError,OverflowError) as exc:
        if isinstance(exc,ValidationError):
            raise
        raise ValidationError("无法核对 ODE 的光斑查询结果，请检查官网是否可用") from exc


def verify_label(label,name,rows,size):
    """Read the named column blocks, not fixed CSV offsets or the DAT flag schema."""
    text=label.decode("ascii")
    def value(data,key):
        m=re.search(r"^\s*"+re.escape(key)+r"\s*=\s*([^\r\n]+)",data,re.M)
        return m[1].strip().strip("\"'").upper() if m else ""
    blocks=re.findall(r"^\s*OBJECT\s*=\s*COLUMN\s*$(.*?)^\s*END_OBJECT\s*=\s*COLUMN\s*$",text,re.M|re.S)
    fields={value(b,"NAME"):value(b,"UNIT") for b in blocks}
    if (value(text,"TARGET_NAME")!="MOON" or value(text,"INSTRUMENT_NAME")!="LUNAR ORBITER LASER ALTIMETER"
            or not value(text,"^TABLE").startswith('("'+name.upper()+'",')
            or value(text,"FILE_RECORDS")!=str(rows+1) or not value(text,"RECORD_BYTES").isdigit()
            or int(value(text,"RECORD_BYTES"))*(rows+1)!=size
            or fields.get("POINT_LONGITUDE")!="DEGREES" or fields.get("POINT_LATITUDE")!="DEGREES"
            or fields.get("POINT_RADIUS")!="KILOMETERS" or not {"POINT_SHOT_FLAG","POINT_SHOT_NUMBER"}<=fields.keys()):
        raise ValidationError("LOLA 点表与 PDS 标签中的行数、单位或目标月球不一致，已停止导入")
    return dict(producer=value(text,"PRODUCER_ID"),created=value(text,"PRODUCT_CREATION_TIME"),
                software=value(text,"SOFTWARE_NAME"),version=value(text,"SOFTWARE_VERSION_ID"))


def verified(folder,key,job):
    """Only reuse complete files with the exact query and content hash."""
    try:
        data=document(folder/"complete.json")
        if data.get("key")!=key:
            return None
        for name,sha in data["files"].items():
            if not re.fullmatch(r"[0-9a-zA-Z_.-]{1,72}",name) or name in (".",".."):
                return None
            path=folder/name
            if path.is_symlink() or not path.is_file() or digest(path,job.check)!=sha:
                return None
        return data
    except InterruptedError:
        raise
    except (ValidationError,OSError,TypeError,KeyError,AttributeError):
        return None


def _publish(folder,key,files,**meta):
    info=dict(key=key,files=files,**meta)
    atomic_json(folder/"complete.json",info)
    return info


def store_file(folder,name,data):
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
        partial=folder/f.name
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            partial.replace(folder/name)
        finally:
            partial.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def resource(root,stage,urls,job):
    key=fingerprint(urls)
    folder=directory(root,key,True)
    hit=verified(folder,key,job)
    if hit is not None and set(hit["files"])==set(urls):
        return folder,hit,True
    hashes={}
    for name,url in urls.items():
        job.update(stage=f"正在核对{stage} · {name}")
        data,_=fetch(url,job,40*1024**2 if name=="rdrindex.tab" else 16*1024**2)
        hashes[name]=store_file(folder,name,data)
    if "rdrindex.lbl" in urls:
        s=(folder/"rdrindex.lbl").read_text("ascii")
        if not re.search(r"(?m)^RECORD_BYTES\s*=\s*325\s*$",s) or int(re.search(r"(?m)^FILE_RECORDS\s*=\s*(\d+)",s)[1])*325!=(folder/"rdrindex.tab").stat().st_size:
            raise ValidationError("PDS 轨道产品索引已更新或文件不完整，请重试")
    return folder,_publish(folder,key,hashes,urls=urls),False


def catalog_snapshot(job):
    raw,_=fetch(GDS+"?query=glolardr&output=JSON",job,1024**2)
    try:
        obj=json.loads(raw)["GDSResults"]
        p=obj["Global_Parameters"]
        tag=[p["GlobalMaxProductId"],p["GlobalMaxUTC"],p["MaxObservations"]]
        if obj["Status"]!="Success" or not re.fullmatch("lolardr_[0-9]{9}_dat",tag[0],re.I):
            raise ValueError()
        return tag
    except (ValueError,TypeError,KeyError) as exc:
        raise ValidationError("无法识别 ODE 的观测时间范围，请检查 NASA 接口后重试") from exc


def indices(root,job,*,online):
    """Retrieve only public indexes. Local user data is not sent to NASA."""
    from .laser_orbits import Orbits
    meta=root/"orbits.json"
    if online:
        files,_=fetch(NAIF,job,512*1024)
        versions=re.findall(rb'href="(lro_v([0-9]{2,4})[.]nrb)"',files)
        if not versions:
            raise ValidationError("未在 NAIF 目录识别到 LRO 轨道表，可改用本地轨道表")
        filename=max(versions,key=lambda v:int(v[1]))[0].decode("ascii")
        latest=catalog_snapshot(job)
        # Re-check the mutable PDS product catalog when the ODE release changes.
        urls={"orbits.nrb":NAIF+filename,"rdrindex.lbl":PDS+"rdrindex.lbl","rdrindex.tab":PDS+"rdrindex.tab"}
        entry=directory(root,fingerprint(latest),True)
        space(entry,INDEX_BYTES)
        folder,record,reused=resource(entry,"激光轨道索引",urls,job)
    else:
        if not meta.exists():
            return Orbits(),None
        old=document(meta)
        folder=directory(directory(root,old["snapshot"]),old["key"])
        record=verified(folder,old["key"],job)
        if not record:
            raise ValidationError("已缓存的轨道表校验失败，请联网更新轨道索引或导入新表")
        latest=old["release"]
        reused=True
    result=Orbits(folder/"orbits.nrb",folder/"rdrindex.tab")
    info=dict(record,release=latest,snapshot=fingerprint(latest))
    if online:
        atomic_json(meta,info)
    return result,dict(info,skipped=result.skipped,reused=reused)


def _tile(root,release,box,job):
    key=fingerprint(["gds_point_v1",box,release])
    folder=directory(root,key,True)
    prior=verified(folder,key,job)
    if (prior and prior.get("box")==box and prior.get("release")==release
            and type(prior.get("count")) is int and prior["count"]>=0 and (
            set(prior["files"])=={"spots.csv","spots.lbl"} if prior["count"] else not prior["files"])):
        return key,folder,prior
    return key,folder,None


def plan_ode(root,region,options,job):
    stage=boxes(region,options["buffer_m"],options["margin_m"])
    job.update(stage="核对 NASA ODE 数据时段",total=len(stage))
    release=catalog_snapshot(job)
    blocks={}
    timeouts=0
    while stage:
        box,core=stage.pop()
        if len(blocks)+len(stage)>=MAX_TILES:
            raise ValidationError("光斑数量过多，请缩小范围，或分区检索")
        job.update(stage=f"按帧估算第 {len(blocks)+1} 片的光斑数量",done=len(blocks),total=len(stage)+len(blocks)+1)
        key,folder,cached=_tile(root,release,box,job)
        if key in blocks:
            continue
        if cached:
            item=dict(count=cached["count"],cached=True)
        else:
            try:
                rec=document(folder/"estimate.json") if (folder/"estimate.json").exists() else None
                if rec and (rec.get("box")!=box or rec.get("release")!=release or type(rec["count"]) is not int):
                    rec=None
            except (OSError,ValidationError,KeyError,TypeError):
                rec=None
            smaller=(folder/"smaller.json").is_file()
            if not rec and not smaller:
                try:
                    rec=dict(gds(box,"c",job),box=box,release=release)
                    atomic_json(folder/"estimate.json",rec)
                except ValidationError as exc:
                    if not _slow_query(exc) or timeouts>=2:
                        raise
                    timeouts+=1
                    smaller=True
                    atomic_json(folder/"smaller.json",dict(key=key))
            item=dict(count=rec["count"] if rec else 0,cached=False)
            threshold=POLAR_COUNT if max(abs(box[1]),abs(box[3]))>=85 else MAX_COUNT
            if smaller or item["count"]>threshold:
                if (core[3]-core[1])*math.pi/180*1737400<25 and (core[2]-core[0])*max(
                        0.,math.cos(math.radians(.5*(core[1]+core[3]))))*30324<25:
                    raise ValidationError("此处单片光斑仍过密，请减少查询边界余量后重试")
                children=[(part,list(piece)) for piece in split(core) for part in expanded(piece,options["margin_m"])]
                if any(child==box for child,_ in children):
                    raise ValidationError("边界余量占满了分片，请减小查询余量后重试")
                stage.extend(children)
                continue
        blocks[key]=dict(item,key=key,box=box)
    parts=list(blocks.values())
    count=sum(p["count"] for p in parts)
    transfer=sum((p["count"]+1)*324+16384 for p in parts if not p["cached"])
    return dict(kind="ode",parts=parts,release=release,estimated=count,download=transfer,
                cached=sum(p["cached"] for p in parts),total=len(parts))


def acquire_ode(root,plan,job):
    attachments=[]
    for ix,part in enumerate(plan["parts"]):
        job.check()
        job.update(stage=f"核验第 {ix+1} / {len(plan['parts'])} 片点表和标签",done=ix)
        key,folder,info=_tile(root,plan["release"],part["box"],job)
        if key!=part["key"]:
            raise ValidationError("分片查询范围与估算不一致，请重新估算")
        if info:
            job.add(reused=1)
        elif part.get("cached"):
            raise ValidationError("已估算为复用的光斑分片已缺失或变化，请重新估算下载量")
        else:
            try:
                item=gds(part["box"],"p",job)
            except ValidationError as exc:
                if not _slow_query(exc):
                    raise
                atomic_json(folder/"smaller.json",dict(key=key))
                raise ValidationError("光斑服务生成点表超时，请重新估算以细分该片。已核验的分片会复用") from exc
            hashes={}
            if item["count"]:
                label,_=fetch(item["urls"]["lbl"],job,512*1024)
                data,_=fetch(item["urls"]["csv"],job,MAX_RESULT)
                item["label"]=verify_label(label,item["urls"]["csv"].split("/")[-1],item["count"],len(data))
                if data.count(b"\n")!=item["count"]+1:
                    raise ValidationError("ODE 点表内容不完整，请重试本片")
                hashes["spots.csv"]=store_file(folder,"spots.csv",data)
                hashes["spots.lbl"]=store_file(folder,"spots.lbl",label)
                job.add(received=len(label)+len(data))
            info=_publish(folder,key,hashes,**item,box=part["box"],release=plan["release"])
        attachments.append((folder,info))
        job.update(done=ix+1)
    return attachments


def _cached_cloud(folder,key,url,version,job):
    old=verified(folder,key,job)
    if (old and old.get("version")==version and old.get("url")==url and set(old["files"])=={"spots.xyzi"}
            and (folder/"spots.xyzi").stat().st_size==version["bytes"]):
        return old


def plan_pgda(root,region,kind,job,*,area=None):
    limit=int(kind[-2:])
    if not region or region.get("bounds",{}).get("south",90)>-limit:
        raise ValidationError(f"当前区域与南纬 {limit}° 以南产品无交集，请改选 ODE 按区取点")
    if (area or Area(region,0)).grid["name"]!="Moon_South_Polar":
        raise ValidationError("PGDA 南极点云仅用于南极投影区，请使用 ODE 检索其他位置")
    link=PGDA.format(limit)
    block,version=fetch(link,job,32,byte_range=(0,31))
    size=version["bytes"]
    if len(block)!=32 or size<=0 or size%32 or size>80*1024**3 or not (version["modified"] or version["etag"]):
        raise ValidationError("PGDA 数据大小或版本无法确认，请改用本地点云")
    key=fingerprint([link,version])
    folder=directory(root,key,True)
    old=_cached_cloud(folder,key,link,version,job)
    return dict(kind=kind,url=link,version=version,key=key,estimated=size//32,
                download=0 if old else size,cached=int(bool(old)),total=1)


def acquire_pgda(root,plan,job):
    """Staged, explicitly requested full cloud. Never imply that a spatial
    index exists for an unordered XYZI file. Recheck each completed block."""
    key,version=plan["key"],plan["version"]
    if plan["url"]!=PGDA.format(int(plan["kind"][-2:])) or key!=fingerprint([plan["url"],version]):
        raise ValidationError("PGDA 版本与所选源不符")
    folder=directory(root,key,True)
    old=_cached_cloud(folder,key,plan["url"],version,job)
    target=folder/"spots.xyzi"
    if old is not None:
        job.add(reused=1)
        return target,old
    if plan.get("cached"):
        raise ValidationError("已估算为复用的 PGDA 点云已缺失或变化，请重新估算整包下载量")
    piece=folder/"cloud.part"
    journal=folder/"cloud.json"
    size=version["bytes"]
    try:
        book=document(journal) if journal.exists() else {}
        prior=book["blocks"] if book.get("key")==key and isinstance(book.get("blocks"),list) else []
    except (ValidationError,TypeError,KeyError):
        prior=[]
    hashes=[]
    sha=hashlib.sha256()
    with os.fdopen(os.open(piece,os.O_RDWR|os.O_NOFOLLOW|os.O_CREAT,0o600),"r+b") as out:
        if os.fstat(out.fileno()).st_nlink!=1:
            raise ValidationError("点云临时文件不是独立副本，已停止写入")
        for pos in range(0,size,PART):
            job.check()
            length=min(PART,size-pos)
            job.update(stage="核对与续传 PGDA 南极整包",done=pos,total=size)
            out.seek(pos)
            block=out.read(length) if len(hashes)<len(prior) else b""
            if len(block)!=length or hashlib.sha256(block).hexdigest()!=prior[len(hashes)]:
                space(root,length)
                block,_=fetch(plan["url"],job,length,byte_range=(pos,pos+length-1),expect=version)
                out.seek(pos)
                out.write(block)
                out.flush()
                os.fsync(out.fileno())
                job.add(received=length)
            sha.update(block)
            hashes.append(hashlib.sha256(block).hexdigest())
            atomic_json(journal,dict(key=key,blocks=hashes))
        out.truncate(size)
        out.flush()
        os.fsync(out.fileno())
    piece.replace(target)
    info=_publish(folder,key,{target.name:sha.hexdigest()},version=version,url=plan["url"])
    return target,info


def cache_product(root,path):
    if not path.is_relative_to(root/"laser"):
        return False
    parts=path.relative_to(root/"laser").parts
    return bool(len(parts)==4 and re.fullmatch("[0-9a-f-]{36}",parts[0]) and parts[1]=="cache"
                and re.fullmatch("[0-9a-f]{64}",parts[2]) and parts[3] in ("spots.csv","spots.xyzi"))


def cache_hash(path,info):
    """Only completed, repeatable official data. Never user input or a frozen group."""
    try:
        if path.name=="spots.csv":
            key=fingerprint(["gds_point_v1",info["box"],info["release"]])
            if not info["query"].startswith(GDS+"?query=lolardr&") or not RESULT.fullmatch(info["urls"]["csv"]):
                raise ValueError()
        elif path.name=="spots.xyzi" and info["url"] in (PGDA.format(60),PGDA.format(80)):
            key=fingerprint([info["url"],info["version"]])
        else:
            raise ValueError()
        if info["key"]!=key or path.parent.name!=key:
            raise ValueError()
        return info["files"][path.name]
    except (ValueError,KeyError,AttributeError,TypeError) as exc:
        raise ValidationError("缺少完整的 LOLA 获取凭据，保留原文件") from exc

