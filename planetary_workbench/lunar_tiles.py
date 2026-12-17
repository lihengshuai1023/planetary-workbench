"""NASA Moon Trek 白名单瓦片代理；只加载当前视图并复用本地缓存。"""

import fcntl
import hashlib
import io
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image,ImageChops

from .auditstate import atomic_json
from .data_inventory import record_use, reserve_cache
from .domain import ValidationError
from .store import now

REGISTRY=Path(__file__).parent/"web"/"assets"/"lunar-wmts.json"


class LunarTiles:
    def __init__(self,root):
        self.root=Path(root);self.layers={item['id']:item for item in json.loads(REGISTRY.read_text())}
        self.network=threading.BoundedSemaphore(4)
        self.data_dir = self.root.parent.parent if self.root.parts[-2:] == ("cache", "lunar-tiles") else None

    def _used(self, image, record):
        # 独立调用方也可以自定义瓦片根目录，不能向其上级目录写数据库。
        if self.data_dir:
            record_use(self.data_dir, (image, record))

    def config(self):
        return {"layers":list(self.layers.values()),"credit":"NASA Moon Trek / LRO / LROC / USGS",
                "source_url":"https://trek.nasa.gov/tiles/apidoc/trekAPI.html?body=moon","radius_m":1737400,
                "notice":"全球 WAC 原始约100 m；极区 NAC 原始1 m，当前瓦片末级约4.18 m。像元间距不是定位精度。无数据处透明，不伪造细节。",
                "cache":str(self.root),"network_limit":4}

    def tile(self,layer,z,y,x):
        if layer not in self.layers:raise ValidationError("不支持的月球图层")
        item=self.layers[layer]
        if any(type(v) is not int or v<0 for v in (z,y,x)) or z>=len(item['grids']):raise ValidationError("无效的瓦片级别或坐标")
        grid=item['grids'][z]
        if x>=grid['size'][0] or y>=grid['size'][1]:raise ValidationError("瓦片超出图层范围")
        directory=self.root/layer/str(z)/str(y);directory.mkdir(parents=True,exist_ok=True)
        image_path=directory/f"{x}.png";record_path=directory/f"{x}.json"
        with (directory/f"{x}.lock").open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if image_path.is_file() and record_path.is_file() and image_path.stat().st_size<=2*1024**2 and record_path.stat().st_size<=65536:
                try:
                    data=image_path.read_bytes();record=json.loads(record_path.read_text())
                    if len(data)<=2*1024**2 and hashlib.sha256(data).hexdigest()==record['sha256']:
                        self._used(image_path, record_path)
                        return data
                except (OSError,ValueError,KeyError,TypeError):pass
            url=item['template'].replace('{TileMatrix}',grid['id']).replace('{TileRow}',str(y)).replace('{TileCol}',str(x))
            if not url.startswith('https://trek.nasa.gov/tiles/Moon/'):raise ValidationError('非白名单瓦片来源')
            with self.network:
                request=urllib.request.Request(url,headers={'User-Agent':'PlanetaryWorkbench/0.6 lunar tile cache'})
                try:
                    with urllib.request.urlopen(request,timeout=15) as response:
                        if not response.geturl().startswith('https://trek.nasa.gov/tiles/Moon/'):raise ValidationError('瓦片重定向到非白名单来源')
                        raw=response.read(2*1024**2+1)
                except urllib.error.HTTPError as exc:
                    if exc.code!=404:raise
                    # 官方无瓦片覆盖；只缓存透明空瓦片，来源与无数据状态明示。
                    raw=None
            if raw is not None and len(raw)>2*1024**2:raise ValidationError('瓦片体积超过上限')
            if raw is None:
                image=Image.new('RGBA',(256,256),(0,0,0,0))
            else:
                with Image.open(io.BytesIO(raw)) as original:
                    if original.size!=(256,256):raise ValidationError('瓦片尺寸不正确')
                    image=original.convert('RGBA')
                if layer.endswith('_nac'):
                    r,g,b,a=image.split();valid=ImageChops.lighter(ImageChops.lighter(r,g),b).point(lambda value:255 if value else 0)
                    image.putalpha(ImageChops.darker(a,valid))
            stream=io.BytesIO();image.save(stream,format='PNG',compress_level=3);image.close();data=stream.getvalue()
            record = {'source_url':url,'source_sha256':hashlib.sha256(raw).hexdigest() if raw is not None else None,
                'sha256':hashlib.sha256(data).hexdigest(),'downloaded_at':now(),'no_coverage':raw is None,'projection':item['projection'],
                'display_processing':'NAC nodata=0 transparent' if layer.endswith('_nac') else 'display PNG encoding'}
            if self.data_dir:
                # 与 atomic_json 的编码和尾换行一致。超限仍正常显示，不写入本地缓存。
                size = len(data) + len(json.dumps(record, ensure_ascii=False, indent=2).encode()) + 1
                current = sum(p.stat().st_size for p in (image_path, record_path)
                              if not p.is_symlink() and p.is_file())
                if not reserve_cache(self.data_dir, size - current):
                    return data
            temporary=image_path.with_suffix('.part');temporary.write_bytes(data);temporary.replace(image_path)
            atomic_json(record_path,record)
            self._used(image_path, record_path)
            return data
