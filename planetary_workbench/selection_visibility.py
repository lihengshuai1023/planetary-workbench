"""只复用同一研究区、参考地形和观测的遮挡结果，不把未检查区判作无遮挡。"""
from . import terrain_analysis,stereo_pairs as sp
from .auditstate import fingerprint
from .production_inputs import check_source
from .domain import ValidationError
from .coverage_grid import pack


def visibility(service,task_id,grid,region,rows):
    from pyproj import Transformer
    import io
    import numpy as np
    from PIL import Image
    checked={}
    task=service.store.get_task(task_id)
    for report in terrain_analysis.history(service,task_id):
        if report["region_sha256"]!=fingerprint(region) or report["options"].get("source")=="manual":
            continue
        if report["reference"]["id"]!=(task.get("reference_dem") or {}).get("product_id"):
            continue
        views=report["views"]
        key=tuple(sorted(sp.identity(v["product"]) or "" for v in views))
        if not key or key in checked or any(k not in rows for k in key):
            continue
        if any(v.get("observer")!=(sp.compact(rows[sp.identity(v["product"])]) or {}).get("observer") for v in views):
            continue
        try:
            check_source(report["reference"])
            raw,_=terrain_analysis.artifact(service,task_id,report["id"],"visibility.tif")
            data=np.asarray(Image.open(io.BytesIO(raw)))
        except (ValueError,ValidationError,OSError):
            continue
        spec=report["grid"]
        x,y=Transformer.from_crs(grid.proj,spec["proj"],always_xy=True).transform(grid.x,grid.y)
        ix=np.floor((x-spec["extent"][0])/spec["resolution_m"]).astype(int)
        iy=np.floor((spec["extent"][3]-y)/spec["resolution_m"]).astype(int)
        inside=(ix>=0)&(iy>=0)&(ix<data.shape[1])&(iy<data.shape[0])
        codes=np.zeros(grid.w*grid.h,dtype="u1")
        codes[grid.indices[inside]]=data[iy[inside],ix[inside]]
        checked[key]=(pack(codes==1),pack(codes==2))
    return checked
