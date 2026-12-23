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
VERSION = 2


def key(region):
    return fingerprint([VERSION, SIDE, region]) if region else ""


def pack(mask):
    import numpy as np
    return int.from_bytes(np.packbits(mask, bitorder="little").tobytes(), "little")


class Grid:
    def __init__(self, region):
        if not region:
            raise ValidationError("请先在「研究区」画出要分析的范围并保存")
        from .stereo_pairs import dependencies, GEO
        np, sh, Transformer, shape, transform = dependencies()
        self.key = key(region)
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
        self.scale = max(x1-x0,y1-y0)/SIDE
        self.w, self.h = [min(SIDE, max(1, math.ceil(n/self.scale))) for n in (x1-x0,y1-y0)]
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
            raise ValidationError("该研究区相对网格过窄或过于零散，请分区分析")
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


def sample(grid, path, directory, prefix=None, *, remote=None, display=False, source="本地已配准影像", planes=None, expected=None):
    """统一从等面积格网的像元中心逆变换。普通未定位缩略图只供对照。"""
    import numpy as np
    from pyproj import Transformer
    path = Path(path).resolve()
    nac = remote and remote.remote.url.lower().endswith("_pyr.tif")
    offset = remote.preview_directory() if nac else None
    info = _gdal(directory,prefix,path=str(path),directory_offset=offset)
    if not remote and expected:
        from .stereo_pairs import identity
        if identity(str(info["identity"] or "")) != expected or info["product"] not in ("ortho","geometry"):
            raise ValidationError("本地投影影像未记录与当前景一致的来源，须先核验来源")
        source="本地球体粗投影 · 未消除地形位移" if info["product"]=="geometry" else "本地单景正射影像"
    levels=info["levels"]
    full=levels[0]
    geo=info["transform"]
    registered = bool(not nac and info["proj"] and geo and geo[1]>0 and geo[5]<0 and geo[2]==geo[4]==0)
    if not registered and not display:
        raise ValidationError("缺少可靠的月球米制坐标，无法叠加或计算有效覆盖")
    if remote and registered and not display and (info["dtype"]!="Float32" or not info["has_nodata"]):
        raise ValidationError("原始辐亮度产品缺少可用的 32 位数据或 NoData 定义")
    if not remote and (info["product"] not in (None,"","ortho","geometry") or
                       (not info["has_nodata"] and info["mask"]==1)):
        raise ValidationError("本地文件须为有 NoData 或有效掩膜的已配准影像")
    if registered:
        transform=Transformer.from_crs(grid.proj,info["proj"],always_xy=True)
        east,north=transform.transform(grid.x,grid.y)
        cols,rows=(east-geo[0])/geo[1],(north-geo[3])/geo[5]
        inside = (cols>=0)&(cols<full["width"])&(rows>=0)&(rows<full["height"])
        if not inside.any():
            raise ValidationError("投影栅格未命中研究区采样点，请核对位置或缩小研究区")
        shape = (grid.h,grid.w)
        at = grid.indices[inside]
        scale=lambda v: max(geo[1]*full["width"]/v["width"],-geo[5]*full["height"]/v["height"])
        # 首选不粗于目标网格的最接近层，块数或下载预算不足再尝试下一层。
        start=max((i for i,v in enumerate(levels) if scale(v)<=grid.scale),default=0)
        if not remote:
            start=0
    else:
        start=next((i for i,v in enumerate(levels) if max(v["width"],v["height"])<=1024),len(levels)-1)
    for index in range(start,len(levels)):
        level=levels[index]
        width,height=level["width"],level["height"]
        bw,bh=level["block"]
        if min(width,height,bw,bh)<1 or max(width,height)>2**23:
            raise ValidationError("预览网格尺寸异常")
        if registered:
            x=np.floor(cols[inside]*width/full["width"]).astype(np.int64).clip(0,width-1)
            y=np.floor(rows[inside]*height/full["height"]).astype(np.int64).clip(0,height-1)
        else:
            ratio=min(1,1024/max(width,height))
            shape=(max(1,round(height*ratio)),max(1,round(width*ratio)))
            y,x=np.indices(shape,dtype=np.int64)
            x,y=(x.ravel()*width//shape[1]),(y.ravel()*height//shape[0])
            at=np.arange(len(x))
        blocks=np.unique(y//bh*math.ceil(width/bw)+x//bw).tolist()
        if remote:
            if len(blocks)>40 or remote.load(level,blocks) is False:
                continue
        elif len(blocks)>6000:
            continue
        np.save(directory/"indices.npy",np.asarray([x,y]),allow_pickle=False)
        _gdal(directory,prefix,path=str(path),level=index,remote=bool(remote),blocks=blocks,directory_offset=offset,
              zero_null=bool(display and registered))
        with np.load(directory/"pixels.npz",allow_pickle=False) as sampled:
            values = np.zeros(math.prod(shape),dtype=np.float32)
            valid = np.zeros(math.prod(shape),dtype=bool)
            values[at]=sampled["values"]
            valid[at]=sampled["valid"]
        image=_display(values.reshape(shape),valid.reshape(shape),shape)
        meta=dict(source=source,level=index,method="overview" if index else "native",
                  sample_m=round(grid.scale,4),source_m=round(scale(level),4) if registered else None,
                  bytes=remote.remote.bytes if remote else 0,registered=registered)
        if not registered:
            return dict(meta,status="unknown",reason="官方预览未附可靠月球投影，仅供查看，需用本地正射影像复核"),None,image
        bits=pack(valid)
        meta.update(status="estimated", coverage=grid.percent(bits), cells=bits.bit_count(),
                    native_check=not remote and not index, product_kind=info["product"],
                    unit=info["unit"] or ("display" if display else "radiance" if remote else "unknown"))
        if planes is not None:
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
        return meta,bits,image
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
                               display=is_nac or stretched,source=label,planes=planes)
        meta.update(url=url,version=reader.remote.etag,ranges=reader.remote.requests)
        return meta,bits,image
