"""月球研究区等面积采样。每个任务在相同的研究区上共享同一套位掩膜。"""
import base64
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .auditstate import fingerprint
from .dependencies import child_environment
from .domain import ValidationError
from .production_grid import RADIUS, _project_grid

SIDE = 384
MAX_SIDE = 1536
VERSION = 3
READ_LIMIT = 2**20


class Stopped(Exception):
    """采样在可恢复边界响应停止请求。"""


class NoStudySamples(ValidationError):
    """研究区无采样点时，独立的整景采样仍可能可用。"""


class SceneSourceRequired(ValidationError):
    """相同足迹和投影无法提供整景成像率。研究区结果仍可用。"""


def key(region, sample_m=0, *, version=VERSION):
    # 分块数、执行顺序和并行度都不会改变同一个像元中心的空间位置。
    parts = [version, SIDE, region]
    if sample_m:
        parts += ["fixed", float(sample_m)]
    return fingerprint(parts) if region else ""


def external_mask(path):
    """独立 .msk 不属于当前登记版本，不能静默忽略或拼入原有缓存。"""
    return any(os.path.lexists(str(path)+suffix) for suffix in (".msk",".MSK"))


def geometry_keys(region, sample_m=0):
    """Only for geometry. V3 changed TIFF reads, not the grid or cell indices."""
    return (key(region,sample_m), key(region,sample_m,version=2))


def pack(mask):
    import numpy as np
    return int.from_bytes(np.packbits(mask, bitorder="little").tobytes(), "little")


class Grid:
    def __init__(self, region, sample_m=0):
        if not region:
            raise ValidationError("请先在「研究区」画出要分析的范围并保存")
        from .stereo_pairs import dependencies, GEO
        np, sh, Transformer, shape, transform = dependencies()
        if type(sample_m) not in (int,float) or not 0 <= sample_m <= 100000:
            raise ValidationError("分析采样间距应为 0（自动）至 100000 米")
        self.key = key(region,sample_m)
        grid = _project_grid(region, 1)
        lon, lat = grid["center_lonlat"]
        self.proj = f"+proj=laea +lat_0={lat} +lon_0={lon} +R={RADIUS} +units=m +x_0=0 +y_0=0 +no_defs"
        self.forward = Transformer.from_crs(GEO, self.proj, always_xy=True)
        raw = shape(grid["mask"])
        raw = sh.segmentize(raw, max(200.0, raw.length / 30000))
        self.area = transform(Transformer.from_crs(grid["proj"],self.proj,always_xy=True).transform, raw)
        if not self.area.is_valid or self.area.is_empty or self.area.area <= 0:
            raise ValidationError("研究区无法投影至月球等面积网格，请核对边界")
        x0,y0,x1,y1 = self.area.bounds
        span=max(x1-x0,y1-y0)
        self.scale = float(sample_m) or span/SIDE
        if sample_m and self.scale < span/MAX_SIDE:
            minimum=math.ceil(span/MAX_SIDE*100)/100
            raise ValidationError(f"采样过密，请将采样间距设为至少 {minimum:g} 米或选择自动。每边最多 {MAX_SIDE} 格")
        side=MAX_SIDE if sample_m else SIDE
        self.w, self.h = [min(side, max(1, math.ceil(n/self.scale))) for n in (x1-x0,y1-y0)]
        x0 = (x0+x1-self.w*self.scale)/2
        y1 = (y0+y1+self.h*self.scale)/2
        self.extent = [x0, y1-self.h*self.scale, x0+self.w*self.scale, y1]
        x = x0+(np.arange(self.w)+.5)*self.scale
        y = y1-(np.arange(self.h)+.5)*self.scale
        sh.prepare(self.area)
        mask = sh.intersects_xy(self.area,x[None,:],y[:,None])
        self.inside = pack(mask)
        self.n = self.inside.bit_count()
        if not self.n or abs(self.n*self.scale**2/self.area.area-1)>.1:
            raise ValidationError("当前网格无法准确表示研究区，请减小采样间距或缩小研究区")
        self.indices = np.flatnonzero(mask)
        rows,cols = np.nonzero(mask)
        self.x,self.y = x[cols],y[rows]
        self.bytes = (self.w*self.h+7)//8

    def expand(self,bits):
        import numpy as np
        buf = bits.to_bytes(self.bytes, "little")
        return np.unpackbits(np.frombuffer(buf, "u1"),count=self.w*self.h,bitorder="little").reshape(self.h,self.w).astype(bool)

    def percent(self,bits):
        return 100*(bits & self.inside).bit_count()/self.n

    def boundary(self):
        """等面积采样网格边缘一圈，包含内环。用于提示掩膜重采样的敏感区。"""
        import numpy as np
        a = np.pad(self.expand(self.inside),1)
        interior = a[1:-1,:-2] & a[1:-1,2:] & a[:-2,1:-1] & a[2:,1:-1]
        return self.inside & ~pack(interior)

    def description(self):
        return dict(key=self.key,proj=self.proj,extent=self.extent,width=self.w,height=self.h,
                    sample_m=round(self.scale,4),cells=self.n,area_m2=self.area.area)

    def footprint(self,outline):
        from .stereo_pairs import projected, dependencies
        np,sh,*_ = dependencies()
        if not outline:
            return None
        try:
            poly = projected(outline,self.forward)
            sh.prepare(poly)
            mask = np.zeros(self.h*self.w,bool)
            mask[self.indices] = sh.intersects_xy(poly,self.x,self.y)
            return pack(mask)
        except (KeyError,TypeError,ValueError,sh.errors.GEOSException):
            return None


def png(array):
    from PIL import Image
    data = io.BytesIO()
    Image.fromarray(array).save(data,format="PNG")
    return data.getvalue()


def overlay(grid,bits,color):
    import numpy as np
    pixels = np.zeros((grid.h,grid.w,4),dtype=np.uint8)
    pixels[grid.expand(bits)]=color
    return base64.b64encode(png(pixels)).decode()


def _gdal(directory, prefix, **request):
    executable = str(Path(prefix)/"bin/python") if prefix else sys.executable
    env = child_environment(prefix) if prefix else os.environ.copy()
    env.update(GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF", OPENBLAS_NUM_THREADS="1")
    try:
        result = subprocess.run([executable,"-I","-B",str(Path(__file__).with_name("coverage_gdal.py"))],
                                cwd=directory,env=env,capture_output=True,text=True,timeout=45,
                                input=json.dumps(request))
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise ValidationError("预览计算未完成，请检查「基础配置」的 GDAL 环境") from exc
    if result.returncode:
        if "No module named" in result.stderr:
            raise ValidationError("有效区分析需要 GDAL 和 NumPy，请在「基础配置」中补齐科研环境")
        raise ValidationError(result.stderr.strip()[-300:] or "栅格读取失败")
    return json.loads(result.stdout)


def _display(values,valid,shape):
    import numpy as np
    pixels = np.zeros((*shape,4),dtype="u1")
    if valid.any():
        selected=values[valid].astype(float)
        low,high=np.percentile(selected,[1,99])
        tones=(np.full(selected.size,145) if high<=low else np.clip((selected-low)*255/(high-low),0,255))
        pixels[valid,:3]=tones[:,None]
        pixels[valid,3]=255
    return png(pixels)


def _study_projection(grid, info):
    """经度连续的圆柱图幅沿用整景投影的经度分支，包括分区采样。"""
    import numpy as np
    from functools import partial
    from types import SimpleNamespace
    from pyproj import Transformer
    from .scene_sampling import _projections
    if not any(v in info["proj"].split() for v in ("+proj=eqc","+proj=merc","+proj=cea","+proj=mill")):
        return Transformer.from_crs(grid.proj,info["proj"],always_xy=True)
    geo=info["transform"]
    full=info["levels"][0]
    center=geo[0]+geo[1]*full["width"]/2,geo[3]+geo[5]*full["height"]/2
    _,continuous=_projections(grid.proj, info["proj"], center, np, Transformer)
    return SimpleNamespace(transform=partial(continuous,errcheck=False))


def _verified_rate(prior, token, outline):
    if (not isinstance(prior,dict) or not outline or prior.get("scene_source_token")!=token
            or prior.get("scene_footprint_key")!=fingerprint(outline)):
        return False
    info=prior.get("scene_rate_info")
    if not isinstance(info,dict):
        return False
    rate=prior.get("scene_rate")
    valid,total=info.get("valid_cells"),info.get("total_cells")
    covered,area=info.get("valid_area_m2"),info.get("area_m2")
    return (type(rate) in (float,int) and 0<=rate<=100 and type(valid) is type(total) is int
            and total>0 and 0<=valid<=total and math.isclose(rate,100*valid/total)
            and type(area) in (float,int) and type(covered) in (float,int)
            and 0<area<math.inf and 0<=covered<math.inf and math.isclose(covered/area,valid/total))


def _scene_rate(outline,info,path,directory,prefix,remote,display,source,poll):
    """对整景足迹做独立等面积采样。仅复用本景的分段预算，不请求整幅原图。"""
    import numpy as np
    from .scene_sampling import samples
    if not outline:
        raise SceneSourceRequired("缺少可靠的整景足迹，请先在历史检索中核验并补齐足迹")
    if not remote and info.get("run") and not info.get("clip_grid"):
        raise SceneSourceRequired("无法核对生产时的裁切范围，请使用保留运行快照的完整单景投影")
    try:
        cols,rows,spacing,area=samples(outline,info)
    except ValidationError as exc:
        raise SceneSourceRequired(str(exc)) from exc
    full=info["levels"][0]
    geo=info["transform"]
    def resolution(level):
        return max(geo[1]*full["width"]/level["width"], -geo[5]*full["height"]/level["height"])

    # 先选最接近等面积格距的概览。只要预算允许，本地优先读原始分辨率掩膜。
    levels=info["levels"]
    start=0
    if remote:
        start=max((i for i,level in enumerate(levels) if i and resolution(level)<=spacing),default=1)
    for index in range(start,len(levels)):
        poll()
        level=levels[index]
        width,height=level["width"],level["height"]
        bw,bh=level["block"]
        if min(width,height,bw,bh)<1 or bw*bh>16_777_216 or max(width,height)>2**23:
            raise SceneSourceRequired("整景采样的栅格尺寸异常，请核对完整单景投影")
        x=np.floor(cols*width/full["width"]).astype(np.int64).clip(0,width-1)
        y=np.floor(rows*height/full["height"]).astype(np.int64).clip(0,height-1)
        blocks=np.unique(y//bh*math.ceil(width/bw)+x//bw)
        if len(blocks)>(40 if remote else 6000) or len(blocks)*bw*bh>128*1024**2:
            continue
        # 重复采同一个概览像元不能提供新的空间信息。
        distinct=int(np.unique(y*width+x).size)
        if index and distinct<64:
            raise SceneSourceRequired("概览在足迹内的像元过少，请使用分辨率更高的完整单景投影")
        if remote and remote.load(level,blocks.tolist()) is False:
            continue
        poll()
        np.save(directory/"indices.npy",np.asarray([x,y]),allow_pickle=False)
        _gdal(directory,prefix,path=str(path),level=index,remote=bool(remote),
              blocks=blocks.tolist() if remote else [],zero_null=bool(display))
        with np.load(directory/"pixels.npz",allow_pickle=False) as sampled:
            valid=sampled["valid"]
        if valid.shape!=x.shape or valid.dtype.kind!="b":
            raise ValidationError("整景采样结果不完整，请重新分析")
        count=int(np.count_nonzero(valid))
        total=len(x)
        details=dict(estimated=True,source=source,level=index,method="overview" if index else "native",
                     source_m=round(resolution(level),5),sample_m=round(spacing,5),
                     total_cells=total,valid_cells=count,source_pixels=distinct,
                     area_m2=area,valid_area_m2=area*count/total)
        return dict(scene_rate=100*count/total,scene_rate_info=details)
    raise SceneSourceRequired("分段预算内没有可用的整景概览，请使用本地完整投影" if remote
                              else "本地整景涉及过多数据块，请为影像建立概览后重新分析")


LOCAL_PROJECTIONS = {
    "ortho": "本地单景正射影像",
    "asp_ortho": "本地 ASP 正射影像 · 仅供覆盖与纹理估算",
    "geometry": "本地球体粗投影 · 未消除地形位移",
}


def sample(grid, path, directory, prefix=None, *, remote=None, display=False, source="本地已配准影像",
           planes=None, expected=None, outline=None, poll=lambda:None, clip_grid=None):
    """统一从等面积格网的像元中心逆变换。普通未定位缩略图只供对照。"""
    import numpy as np
    path = Path(path).resolve()
    if not remote and external_mask(path):
        raise ValidationError("检测到外部 .msk 掩膜，无法核验其文件版本。请改用带内嵌掩膜的单景投影")
    nac = remote and remote.remote.url.lower().endswith("_pyr.tif")
    offset = remote.preview_directory() if nac else None
    info = _gdal(directory,prefix,path=str(path),directory_offset=offset)
    if not remote and expected:
        from .stereo_pairs import identity
        if identity(str(info["identity"] or "")) != expected or info["product"] not in LOCAL_PROJECTIONS:
            raise ValidationError("本地投影影像未记录与当前景一致的来源，须先核验来源")
        source=LOCAL_PROJECTIONS[info["product"]]
    levels=info["levels"]
    full=levels[0]
    geo=info["transform"]
    registered = bool(not nac and info["proj"] and geo and geo[1]>0 and geo[5]<0 and geo[2]==geo[4]==0)
    if not registered and not display:
        raise ValidationError("缺少可靠的月球米制坐标，无法叠加或计算有效覆盖")
    if remote and registered and not display and (info["dtype"]!="Float32" or not info["has_nodata"]):
        raise ValidationError("原始辐亮度产品缺少可用的 32 位数据或 NoData 定义")
    # 独立掩膜有自己的 TIFF 块目录，概览层上的掩膜标志也可能不同。
    if remote and info["mask"] not in (1,8):  # GMF_ALL_VALID / GMF_NODATA
        raise ValidationError("不支持带独立掩膜的远程 TIFF，未读完整掩膜")
    if not remote and ((info["product"] and info["product"] not in LOCAL_PROJECTIONS) or
                       (not info["has_nodata"] and info["mask"]==1)):
        raise ValidationError("本地文件须为有 NoData 或有效掩膜的已配准影像")
    session=getattr(grid,"partition",None) if registered else None

    def finish(meta,bits,image):
        from .download_manifest import SourceBusy
        from .archive_files import attrs
        # 只沿用整景估算。研究区掩膜、覆盖率、纹理和预览始终来自本次格网。
        version=([remote.remote.url,remote.remote.etag,remote.remote.size] if remote else
                 [str(path),attrs(path.stat()),clip_grid])
        token=fingerprint(["scene-v1",version,display,source])
        meta["scene_source_token"]=token
        prior=getattr(grid,"prior_scene_rate",None)
        # 只有原文件版本、完整足迹都没变时，另一批分区才能沿用同一份整景采样。
        previous=session.old["meta"] if session and session.old and not session.force else {}
        for cached in (prior,previous):
            if _verified_rate(cached,token,outline):
                meta.update(scene_rate=cached["scene_rate"],scene_rate_info=cached["scene_rate_info"],
                            scene_rate_reused=True)
                return meta,bits,image
        try:
            poll()
            if clip_grid:
                info["clip_grid"]=clip_grid
            meta.update(_scene_rate(outline,info,path,directory,prefix,remote,display,source,poll))
        except SourceBusy as exc:
            meta["scene_rate_info"]=dict(reason=str(exc),retryable=True)
            meta["_stop_after_save"]=str(exc)
        except Stopped:
            # 保留已读完的研究区或分区断点。停止后不继续读块。
            meta["scene_rate_info"]=dict(reason="已停止整景采样，可重试",retryable=True)
        except SceneSourceRequired as exc:
            meta["scene_rate_info"]=dict(reason=str(exc)[:300],retryable=False,requires_source=True)
        except (ValueError,OSError,ArithmeticError,KeyError) as exc:
            meta["scene_rate_info"]=dict(reason=str(exc)[:300] or "未能完成整景采样",retryable=True)
        if remote:
            meta["bytes"]=remote.remote.bytes
        return meta,bits,image

    def outside(error):
        if not outline:
            raise error
        result=finish(dict(status="unknown",source=source,registered=True,reason=str(error)),None,None)
        if result[0].get("_stop_after_save"):
            from .download_manifest import SourceBusy
            raise SourceBusy(result[0]["_stop_after_save"])
        if "scene_rate" not in result[0]:
            raise error
        return result

    if session and planes is None:
        planes={}
    if registered:
        transform=_study_projection(grid,info)
        if session:
            token=(fingerprint([remote.remote.url,remote.remote.etag,remote.remote.size]) if remote else
                   fingerprint([str(path),path.stat().st_size,path.stat().st_mtime_ns]))
            session.prepare(token)
            try:
                cols,rows,at=session.locations(transform,geo,full)
            except NoStudySamples as exc:
                return outside(exc)
        else:
            east,north=transform.transform(grid.x,grid.y)
            cols,rows=(east-geo[0])/geo[1],(north-geo[3])/geo[5]
            inside = (cols>=0)&(cols<full["width"])&(rows>=0)&(rows<full["height"])
            if not inside.any():
                return outside(NoStudySamples("投影栅格未命中研究区采样点，请核对位置或缩小研究区"))
            at = grid.indices[inside]
            cols,rows=cols[inside],rows[inside]
        shape = (grid.h,grid.w)
        scale=lambda v: max(geo[1]*full["width"]/v["width"],-geo[5]*full["height"]/v["height"])
        # 首选不粗于目标网格的最接近层，块数或下载预算不足再尝试下一层。
        start=max((i for i,v in enumerate(levels) if scale(v)<=grid.scale),default=0)
        if not remote:
            start=0
        if session and session.old:
            start=session.old["meta"]["level"]
    else:
        start=next((i for i,v in enumerate(levels) if max(v["width"],v["height"])<=1024),len(levels)-1)
    for index in range(start,len(levels)):
        level=levels[index]
        width,height=level["width"],level["height"]
        bw,bh=level["block"]
        if min(width,height,bw,bh)<1 or max(width,height)>2**23:
            raise ValidationError("预览网格尺寸异常")
        if registered:
            x=np.floor(cols*width/full["width"]).astype(np.int64).clip(0,width-1)
            y=np.floor(rows*height/full["height"]).astype(np.int64).clip(0,height-1)
        else:
            ratio=min(1,1024/max(width,height))
            shape=(max(1,round(height*ratio)),max(1,round(width*ratio)))
            y,x=np.indices(shape,dtype=np.int64)
            x,y=(x.ravel()*width//shape[1]),(y.ravel()*height//shape[0])
            at=np.arange(len(x))
        blocks=np.unique(y//bh*math.ceil(width/bw)+x//bw).tolist()
        if remote:
            if len(blocks)>40 or (blocks and remote.load(level,blocks) is False):
                continue
        elif not session and len(blocks)>6000:
            continue
        values = np.zeros(math.prod(shape),dtype=np.float32)
        valid = np.zeros(math.prod(shape),dtype=bool)
        # 坐标按分块核心排列。合并小窗的读取请求，同景共用一次远端文件和分段预算。
        step=READ_LIMIT
        if session:
            step=min(step,session.plan.options["memory_mb"]*2048)
            if not remote and len(blocks)>6000:
                step=min(step,6000)
        target=None
        for first in range(0,len(x),step):
            if session:
                try:
                    session.poll()
                except Stopped:
                    target=session.completed_target(first)
                    if not target:
                        raise
                    break
            sl=slice(first,first+step)
            subset=np.unique(y[sl]//bh*math.ceil(width/bw)+x[sl]//bw).tolist() if remote else []
            np.save(directory/"indices.npy",np.asarray([x[sl],y[sl]]),allow_pickle=False)
            _gdal(directory,prefix,path=str(path),level=index,remote=bool(remote),blocks=subset,directory_offset=offset,
                  zero_null=bool(display and registered))
            with np.load(directory/"pixels.npz",allow_pickle=False) as sampled:
                data,mask=sampled["values"],sampled["valid"]
                if (data.shape!=x[sl].shape or mask.shape!=data.shape or mask.dtype.kind!="b"
                        or not np.isfinite(data[mask]).all()):
                    raise ValidationError("研究区采样结果不完整，未计算覆盖率")
                values[at[sl]]=data
                valid[at[sl]]=mask
        meta=dict(source=source,level=index,method="overview" if index else "native",
                  sample_m=round(grid.scale,4),source_m=round(scale(level),4) if registered else None,
                  bytes=remote.remote.bytes if remote else 0,registered=registered)
        if session:
            session.finish(meta,values,valid,planes,target)
        image=_display(values.reshape(shape),valid.reshape(shape),shape)
        if not registered:
            return dict(meta,status="unknown",reason="官方预览未附可靠月球投影，仅供查看，需用本地正射影像复核"),None,image
        bits=pack(valid)
        if meta.get("status")=="partial":
            return finish(meta,bits,image)
        if session:
            try:
                meta["quality"]=session.quality(values.reshape(shape),valid.reshape(shape),planes)
            except Stopped:
                session.checkpoint(meta,values,valid,planes,grid.inside)
                return meta,bits,image
        meta.update(status="estimated", coverage=grid.percent(bits), cells=bits.bit_count(),
                    native_check=not remote and not index, product_kind=info["product"],
                    unit=info["unit"] or ("display" if display else "radiance" if remote else "unknown"))
        if session:
            for label in ("signal","texture","noisy","directional"):
                meta[label]=grid.percent(planes[label])
            if not remote:
                meta["missing_boundary"]=grid.percent(grid.boundary() & ~bits)
        elif planes is not None:
            from .coverage_quality import diagnose
            risks={}
            usable, texture, quality = diagnose(values.reshape(shape),valid.reshape(shape),risks=risks)
            for k,plane in risks.items():
                planes[k]=pack(plane)
                meta[k]=grid.percent(planes[k])
            if not remote:
                meta["missing_boundary"]=grid.percent(grid.boundary() & ~bits)
            planes.update(signal=pack(usable), texture=pack(texture))
            meta.update(signal=grid.percent(planes["signal"]), texture=grid.percent(planes["texture"]), quality=quality)
        return finish(meta,bits,image)
    raise ValidationError("在本次分段预算内无法取得有效概览，未读取完整文件")


def remote_sample(grid, product, url, prefix=None, poll=lambda:None, *, planes=None):
    from .coverage_cog import Ranges,SparseTIFF
    with tempfile.TemporaryDirectory(prefix="pwb-coverage-") as temp:
        directory = Path(temp)
        reader=SparseTIFF(Ranges(product,url,poll),directory/"sample.tif")
        is_nac=url.lower().endswith("_pyr.tif")
        stretched=url.lower().endswith("_map_stretched.tif")
        label="LROC NAC 浏览图" if is_nac else "ShadowCam 拉伸图" if stretched else "ShadowCam 辐亮度"
        meta,bits,image=sample(grid,reader.path,directory,prefix,remote=reader,
                               display=is_nac or stretched,source=label,planes=planes,
                               outline=product.get("footprint"),poll=poll)
        meta.update(url=url,version=reader.remote.etag,ranges=reader.remote.requests)
        return meta,bits,image
