"""冻结有效区所选核心块。在生产投影中裁剪原研究区，保留原网格原点。"""
import json
import math
import re

from . import coverage_grid, effective_partitions, partitions
from .domain import ValidationError


def validate(scope):
    if (not isinstance(scope,dict) or set(scope)!={"grid_key","options","tile_ids"}
            or not isinstance(scope["grid_key"],str) or not re.fullmatch("[0-9a-f]{64}",scope["grid_key"])
            or not isinstance(scope["options"],dict)):
        raise ValidationError("分区范围无效，请在有效区分析中重新选块")
    ids=effective_partitions.validate_ids(scope["tile_ids"])
    if not ids:
        raise ValidationError("所选分区为空，请重新选择或明确恢复全研究区")
    options=partitions.validate(scope["options"])
    for values in [ids]+[edit["ids"] for edit in options["edits"]]:
        if any(not re.fullmatch(r"(?:R[0-9]+C[0-9]+|M[0-9]+)(?:\.[1-4])*",k) for k in values):
            raise ValidationError("分区编号无效，请重新预览并选块")
    return dict(grid_key=scope["grid_key"],options=options,tile_ids=sorted(ids))


def resolve(region,scope):
    frozen=validate(scope)
    if not region or frozen["grid_key"] not in coverage_grid.geometry_keys(region,frozen["options"]["sample_m"]):
        raise ValidationError("分区研究区或采样版本已变化，请按已保存的研究区重新选块，或恢复全研究区")
    # 不读取检索、实时勾选、当前分区或影像。使用提交时固定的采样格和拆并操作。
    plan=effective_partitions.make(region,frozen["options"])
    tiles,_=effective_partitions.target_for(plan,frozen["tile_ids"])
    return frozen,plan,tiles


def _project_core(sh,transformer,plan,tiles,res,limit):
    # 以整数索引拼接，避免相邻外框相差浮点尾数。裁切只用核心，外扩只用于读取。
    boxes=[sh.box(x,y,x+w,y+h) for x,y,w,h in (tile["window"] for tile in tiles)]
    core=sh.union_all(boxes)
    x0,_,_,y0=plan.grid.extent
    scale=plan.grid.scale
    count=0

    def point(p):
        return transformer.transform(x0+p[0]*scale,y0-p[1]*scale,errcheck=True)

    def ring(line):
        # 每段共享边界使用同一坐标投影。长边即使中点对称，也要进一步检查曲率。
        nonlocal count
        out=[]

        def edge(a,b,start,end,depth):
            nonlocal count
            mid=((a[0]+b[0])/2,(a[1]+b[1])/2)
            m=point(mid)
            chord=((start[0]+end[0])/2,(start[1]+end[1])/2)
            if depth>24 or count>=limit:
                raise ValidationError("所选分区的投影边界过于复杂，请减少选块或增大米/像元")
            if math.dist(m,chord)>res*.01 or math.dist(a,b)*scale>20000:
                edge(a,mid,start,m,depth+1)
                edge(mid,b,m,end,depth+1)
            else:
                count+=1
                out.append(start)

        coords=list(line.coords)
        for a,b in zip(coords,coords[1:]):
            edge(a,b,point(a),point(b),0)
        return out

    return sh.MultiPolygon([sh.Polygon(ring(part.exterior),[ring(hole) for hole in part.interiors])
                            for part in sh.get_parts(core)])


def clip(grid,resolved):
    """先裁切再做全幅尺寸检查，避免按未选区域预估占用或截断孔洞。"""
    from .production_grid import MAX_POINTS
    from .stereo_pairs import dependencies
    _,sh,Transformer,shape,_=dependencies()
    from pyproj.exceptions import ProjError
    from shapely.geometry import mapping

    frozen,plan,tiles=resolved
    res=grid["resolution_m"]
    try:
        tr=Transformer.from_crs(plan.grid.proj,grid["proj"],always_xy=True)
        core=_project_core(sh,tr,plan,tiles,res,MAX_POINTS)
        if not core.is_valid:
            raise ValidationError("选块超出可投影范围，请缩小选择后重试")
        area=shape(grid["mask"]).intersection(core)
        # 接触原边界时可能另产出线或点。只保留有面积的部分。
        polygons=[part for part in sh.get_parts(area) if part.geom_type=="Polygon" and part.area>0]
        clipped=sh.MultiPolygon(polygons)
    except ValidationError:
        raise
    except (sh.errors.GEOSException,ProjError,ValueError) as exc:
        raise ValidationError("分区与研究区相交失败，请重新核对范围和投影") from exc
    if clipped.is_empty or not clipped.is_valid:
        raise ValidationError("所选分区无法在当前投影生成有效的输出范围，请重新选块")
    if sh.get_num_coordinates(clipped)>MAX_POINTS:
        raise ValidationError("选区顶点过多，请减少选块或简化研究区")
    a,b,c,d=clipped.bounds
    # 逆投影轴上常有极小的尾数，避免整行或整列无值带。
    def pixel(v):
        x=v/res
        return round(x) if abs(x-round(x))<1e-8 else x
    left,bottom=math.floor(pixel(a)),math.floor(pixel(b))
    right,top=math.ceil(pixel(c)),math.ceil(pixel(d))
    if right<=left or top<=bottom:
        raise ValidationError("所选分区在当前格距下退化，请缩小米/像元值")
    return dict(grid,width=right-left,height=top-bottom,
                extent=[round(v*res,4) for v in (left,bottom,right,top)],
                mask=json.loads(json.dumps(mapping(clipped),allow_nan=False)),partition_scope=frozen)
