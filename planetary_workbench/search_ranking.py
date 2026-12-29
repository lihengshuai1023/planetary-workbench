"""按用途对整次检索做轻量初筛。只读登记信息和有效区摘要，不访问影像或远程服务。"""
import math
import struct
from pathlib import Path

from . import effective_coverage as ec


PURPOSES = {
    "dom": "先看研究区有效覆盖，再看局部对比度、分辨率和整景成像率。",
    "dem": "先看研究区纹理覆盖，再看有效覆盖和分辨率。这里只排单景，交会角与共同有效区请在立体像对里核对。",
    "local": "优先本地复核和已登记的同景影像，再看有效覆盖。登记只表示编号匹配，应用方案前仍需检查文件。",
}


def _value(n):
    return max(0.,float(n)) if type(n) in (float,int) and math.isfinite(n) else None


def _percent(n):
    if 0 < n < .01:
        return "<0.01%"
    if 99.99 < n < 100:
        return ">99.99%"
    return f"{n:g}%"


class Ranking:
    def __init__(self, order, store, task_id, estimates, *, geometry=True, analysis=True):
        self.order = order
        self.has_area = geometry or analysis
        self.note = PURPOSES[order]
        if not self.has_area:
            self.note = ("优先列出本地已有的同景影像，再按分辨率排序。使用前请核对文件。" if order == "local"
                         else "没有研究区，暂按分辨率从高到低排列。保存研究区后可分析覆盖。")
        elif not geometry and order != "local":
            self.note += "本次未按区检索，缺少覆盖数据时参考分辨率。"
        elif order == "dom":
            self.note += "未分析时参考几何覆盖。"
        self.estimates = estimates
        self.registered = set()
        self.sources = {}
        if order == "local":
            from .selection_local import registered
            from .stereo_pairs import identity
            for item in registered(store, task_id):
                if Path(item["path"]).suffix.lower() not in (".img",".cub",".tif",".tiff"):
                    continue
                scenes = {identity(str(item[k] or "")) for k in ("product_id", "label_product")} - {None}
                if item["conflicts"] or str(item["target"] or "moon").lower()!="moon" or len(scenes)>1:
                    self.sources[item["id"]] = None
                else:
                    self.sources[item["id"]] = scenes
                    self.registered.update(scenes)

    def _data(self, key, geo):
        scene = ec.scene_id(key)
        meta = self.estimates.get(scene,{})
        complete = meta.get("status") not in ("partial","failed","unknown")
        valid = _value(meta.get("coverage")) if complete else None
        texture = _value(meta.get("texture")) if valid is not None else None
        # 旧掩膜可以来自已重新登记的文件。存在明确冲突时不以它提高本地复用优先级。
        source = self.sources.get(meta.get("local_id"), ())
        verified = meta.get("native_check") and valid is not None and source is not None and (not source or scene in source)
        local = 2 if verified else int(scene in self.registered)
        return valid, texture, _value(geo), local, meta

    def key(self, key, geo, resolution, relation):
        valid, texture, geo, local, meta = self._data(key,geo)
        measured = texture if self.order=="dem" else valid
        zero = valid==0 or measured==0 or (valid is None and relation in ("disjoint","touches"))
        tier = 0 if zero else 3 if measured is not None else 2 if valid or geo else 1
        area = measured if measured is not None else valid if valid is not None else geo
        detail = valid
        if self.order!="dem" and valid is not None:
            detail = _value(meta.get("signal"))
        res = _value(resolution)
        # 非负大端浮点的字节顺序即数值顺序，SQLite 与旧快照共用同一个稳定排序键。
        return struct.pack(">BBdddd",local if self.order=="local" and not zero else 0,
                           tier,area or 0.,detail or 0.,1/(1+res) if res else 0.,_value(meta.get("scene_rate")) or 0.)

    def row_key(self, row):
        region = row.get("region_relation") or {}
        return self.key(row["id"],region.get("coverage_percent"),row.get("resolution_m"),region.get("status"))

    def explain(self, row):
        region = row.get("region_relation") or {}
        valid,texture,geo,local,meta = self._data(row["id"], region.get("coverage_percent"))
        if self.order=="local":
            label = ("未匹配登记","同景登记待复核","已在本地复核")[local]
        elif not self.has_area and geo is None and not meta:
            label = "按分辨率" if _value(row.get("resolution_m")) else "分辨率未知"
        elif self.order=="dem" and texture is not None:
            label = f"纹理覆盖 {_percent(texture)}"
        elif valid is not None:
            label = ("纹理待核" if self.order=="dem" and valid else f"有效覆盖 {_percent(valid)}")
        elif meta.get("status")=="partial":
            label = "分区未完成"
        elif meta.get("status")=="failed":
            label = "核验失败"
        elif geo is not None:
            label = f"仅几何 {_percent(geo)}"
        else:
            label = "覆盖待核验"
        row["rank_reason"] = label
