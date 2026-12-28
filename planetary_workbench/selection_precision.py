"""按月球局部切平面估计逐块立体交会能力，不代替真实相机或独立高程检查。"""
import math
from collections import Counter

from .domain import ValidationError
from .coverage_grid import RADIUS,pack


def expected_height_error(slope_difference, resolution, disparity, pose):
    """局部线性化，视差为一对的像素标准差，姿轨项是每景的等效水平误差。"""
    import numpy as np
    sigma=math.hypot(resolution*disparity,math.sqrt(2.)*pose)
    return np.divide(sigma,slope_difference,out=np.full_like(slope_difference,np.inf,dtype=float),
                     where=slope_difference>1e-8)


class Precision:
    def __init__(self,grid,options):
        import numpy as np
        from pyproj import Transformer
        from .stereo_pairs import GEO,number
        if not isinstance(options,dict) or set(options)-{"spacing","rmse","disparity","pose","allow_lola","sampling","metric"}:
            raise ValidationError("请检查 DEM 精度选片的参数")
        if options.get("metric","rmse")!="rmse" or type(options.get("allow_lola",False)) is not bool:
            raise ValidationError("当前精度预估仅支持高程 RMSE（米）")
        self.grid=grid
        self.spacing=number(options.get("spacing"),.1,1000,"目标格距")
        self.target=number(options.get("rmse"),.01,10000,"目标高程 RMSE")
        self.factor=number(options.get("sampling",1),.1,30,"格距和影像像元尺度的最小比值")
        self.pose=number(options["pose"],0,10000,"每景姿轨水平不确定度") if options.get("pose") is not None else None
        self.disparity=number(options["disparity"],.01,50,"预计视差误差") if options.get("disparity") is not None else None
        self.counts=Counter()
        self.unknown=self.weak=self.passable=0
        self.best=[]
        # 在等面积网格的局部块中心计算观察方向，块内仍逐像元相交，精度格距不改变覆盖分母。
        self.edge=max(1,math.ceil(max(grid.w,grid.h)/24))
        x=np.minimum(np.arange(0,grid.w,self.edge)+self.edge*.5,grid.w-.5)
        y=np.minimum(np.arange(0,grid.h,self.edge)+self.edge*.5,grid.h-.5)
        east,north=np.meshgrid(grid.extent[0]+x*grid.scale,grid.extent[3]-y*grid.scale)
        a,b=Transformer.from_crs(grid.proj,GEO,always_xy=True).transform(east,north)
        lon,lat=np.radians(a),np.radians(b)
        self.normal=np.stack((np.cos(lon)*np.cos(lat),np.sin(lon)*np.cos(lat),np.sin(lat)),axis=-1)
        self.rays={}

    def ray(self,entry):
        import numpy as np
        if entry["scene"] not in self.rays:
            u=np.asarray(entry["observer"])-self.normal*RADIUS
            up=(u*self.normal).sum(axis=-1)
            self.rays[entry["scene"]]=np.where((up>0)[...,None],u/np.maximum(up,1)[...,None],np.nan)
        return self.rays[entry["scene"]]

    def expand(self,blocks):
        import numpy as np
        return pack(np.repeat(np.repeat(blocks,self.edge,axis=0),self.edge,axis=1)[:self.grid.h,:self.grid.w])

    def evaluate(self,left,right,common,angle):
        import numpy as np
        if not common:
            self.counts["无共同有效纹理"]+=1
            return 0,None
        reason=None
        if self.disparity is None or self.pose is None:
            reason="未填写预计视差或姿轨误差"
        elif not all(v.get("observer") and v.get("resolution") for v in (left,right)) or angle is None:
            reason="缺少可靠观测方向或像元尺度"
        if reason:
            self.counts[reason]+=1
            self.unknown|=common
            return 0,None
        gsd=max(left["resolution"],right["resolution"])
        if self.spacing+1e-8 < self.factor*gsd:
            self.counts["目标格距小于指定采样门槛"]+=1
            self.weak|=common
            return 0,None
        slope=np.linalg.norm(self.ray(left)-self.ray(right),axis=-1)
        error=expected_height_error(slope,gsd,self.disparity,self.pose)
        measurable=np.isfinite(slope)
        known=common if measurable.all() else common&self.expand(measurable)
        self.unknown|=common&~known
        if not known:
            self.counts["缺少可靠观测方向或像元尺度"]+=1
            return 0,None
        # 乘除产生的一位浮点尾差不能把等于目标值的候选判为超标。
        qualified=(error<=math.nextafter(self.target,math.inf))&measurable
        ok=common if qualified.all() else (common&self.expand(qualified)) if qualified.any() else 0
        self.weak|=known&~ok
        self.passable|=ok
        if not ok:
            self.counts["交会弱或预计误差超标"]+=1
            return 0,None
        self.counts["存在预计达标区域"]+=1
        hits=np.nonzero(self.grid.expand(ok))
        return ok,round(float(np.median(error[hits[0]//self.edge,hits[1]//self.edge])),4)

    def summary(self):
        return dict(reasons=dict(self.counts),block_m=self.edge*self.grid.scale,metric="rmse",
                    spacing_m=self.spacing,target_rmse_m=self.target,disparity_px=self.disparity,
                    pose_m=self.pose,min_spacing_ratio=self.factor,
                    caveat="按星下点和轨高、两景较粗 GSD、独立等方差姿轨项作局部线性估算。未建模系统偏差、相关性和真实匹配失败。未核对遮挡的区域仍须检查。")
