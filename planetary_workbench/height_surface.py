"""A scalar lunar height observation with free horizontal coordinates.

Only observations from the frozen *control* group reach this module. The
neighborhood and uncertainty are frozen at initialization, while XY(P) and
the slope term in the Jacobian are recomputed at every linearization.
"""
from collections import Counter
import math
import numpy as np

R=1737400.


class OutsideSupport(ValueError):
    """A step leaving the measured surface must never gain by losing residuals."""


def mapping(points,proj):
    """Match production_grid on both poles and at the longitude seam."""
    pars=dict(kv.split("=",1) for kv in proj.split() if "=" in kv)
    if float(pars["+R"])!=R or pars.get("+units")!="m":
        raise ValueError("激光点和相机解须使用月球 1737400 米半径及米制投影")
    x,y,z=points.T
    r=np.linalg.norm(points,axis=1)
    unit=points/r[:,None]
    if pars["+proj"]=="stere":
        pole=float(pars["+lat_0"])/90
        if abs(pole)!=1 or float(pars["+lon_0"])!=0 or float(pars["+k"])!=1:
            raise ValueError("仅支持工作台的月球正极投影")
        den=r+pole*z
        if np.any(den<1):
            raise ValueError("量测点接近投影对跖点，请改用该区的极地投影")
        xy=2*R*np.column_stack((y,-pole*x))/den[:,None]
        a=2*R*np.array([[0,1.,0],[-pole,0,0]])
        grad=(a-xy[:,:,None]*(unit+[0,0,pole])[:,None,:])/den[:,None,None]
    elif pars["+proj"]=="eqc":
        d=np.hypot(x,y)
        if np.any(d<1):
            raise ValueError("极点处无法计算该投影的梯度，请用极区投影")
        factor=R*math.cos(math.radians(float(pars["+lat_ts"])))
        lon=np.arctan2(y,x)-math.radians(float(pars["+lon_0"]))
        xy=np.column_stack((factor*((lon+np.pi)%(2*np.pi)-np.pi),R*np.arctan2(z,d)))
        glon=np.column_stack((-y,x,np.zeros(len(x))))*(factor/d**2)[:,None]
        glat=np.column_stack((-z*x/d,-z*y/d,d))*(R/r**2)[:,None]
        grad=np.stack((glon,glat),axis=1)
    else:
        raise ValueError("点集投影不支持高程约束")
    return xy,grad,r,unit


def residual(points,proj,heights):
    xy,grad,r,unit=mapping(points,proj)
    z,slope=heights(xy)
    return r-R-z,unit-np.einsum("ni,nij->nj",slope,grad)


def _mad(errors):
    return 1.4826*np.median(np.abs(errors-np.median(errors)))


def fit_patch(xy,local,opts):
    """A robust plane bounded by its own inlier hull, with per-orbit weight caps."""
    from scipy.spatial import ConvexHull,QhullError
    dx=local[:,:2]-xy
    orbit=local[:,3].astype(np.int64)
    unique,inverse=np.unique(orbit,return_inverse=True)
    if len(unique)<opts["min_orbits"]:
        return "one_track"
    sigma_z,sigma_xy=local[:,4],local[:,5]
    radius=opts["radius_m"]
    z=local[:,2]
    radial=np.linalg.norm(dx,axis=1)
    if radial.min()>radius*.65:
        return "gap"
    design=np.column_stack((np.ones(len(z)),dx/radius))
    base=1/(1+4*(radial/radius)**2)
    # No dense cluster on one orbit may count as many independent repeats.
    base/=np.maximum(1.,np.bincount(inverse,weights=base)[inverse])
    slope=np.zeros(2)
    robust=np.ones(len(z))
    for _ in range(5):
        err2=sigma_z**2+slope.dot(slope)*sigma_xy**2
        weights=base*robust/err2
        normal=design.T@(design*weights[:,None])
        if np.linalg.cond(normal)>1e4:
            return "degenerate"
        beta=np.linalg.solve(normal,design.T@(weights*z))
        slope=beta[1:]/radius
        errors=z-design@beta
        scatter=_mad(errors)
        robust=np.minimum(1.,1.5*np.hypot(np.sqrt(err2),scatter)/np.maximum(np.abs(errors),1e-9))
    good=robust>=.5
    if (good.sum()<opts["min_points"] or
            len(np.unique(orbit[good]))<opts["min_orbits"]):
        return "outliers"
    if np.linalg.norm(slope)>math.tan(math.radians(opts["max_slope_deg"])):
        return "slope"
    if scatter>opts["max_scatter_m"]:
        return "rough"
    try:
        hull=ConvexHull(dx[good])
    except QhullError:
        return "degenerate"
    # Distance from the initial estimate to the nearest supporting edge.
    # This inscribed ball is conservative even after horizontal movement.
    clearance=min(-hull.equations[:,-1].max(),radius*.5)
    if clearance<max(1.,np.median(sigma_xy[good])):
        return "exterior"
    # Standard deviations are engineering assumptions. Preserve surface
    # roughness even for a very large number of shots in the same neighborhood.
    interp=np.linalg.inv(normal)[0,0]
    error=np.sqrt(opts["floor_m"]**2+interp+scatter**2)
    return dict(beta=np.r_[beta[0],slope],sigma=error,clearance=clearance,
                scatter=scatter,orbits=sorted(set(orbit[good].tolist())),shots=int(good.sum()))


class ControlSurface:
    def __init__(self,initial,proj,controls,opts,excluded=()):
        from scipy.spatial import cKDTree
        self.proj=proj
        self.origin=mapping(initial,proj)[0]
        if (controls.ndim!=2 or controls.shape[1]!=6 or not len(controls)
                or not np.isfinite(controls).all() or np.min(controls[:,4])<=0 or np.min(controls[:,5])<0):
            raise ValueError("控制光斑缺少有效坐标、轨号或测量不确定度")
        tree=cKDTree(controls[:,:2])
        count=len(initial)
        self.active=np.zeros(count,dtype=bool)
        self.sigma=np.full(count,np.inf)
        self.beta=np.zeros((count,3))
        self.clearance=np.zeros(count)
        self.outside=np.zeros(count,dtype=bool)
        self.reason=[]
        self.evidence=[]
        cells=Counter()
        keys=[]
        for i,xy in enumerate(self.origin):
            if i in excluded:
                self.reason.append("external_height")
                continue
            _,idx=tree.query(xy,k=opts["neighbors"],distance_upper_bound=opts["radius_m"])
            valid=idx[idx<len(controls)]
            result=("sparse" if len(valid)<opts["min_points"] else fit_patch(xy,controls[valid],opts))
            if isinstance(result,str):
                self.reason.append(result)
                continue
            self.active[i]=True
            self.sigma[i]=result["sigma"]
            self.beta[i]=result.pop("beta")
            self.clearance[i]=result["clearance"]
            self.reason.append("used")
            cell=tuple(np.floor(xy/(opts["radius_m"]*.5)).astype(int))
            bins=[(*cell,k) for k in result["orbits"]]
            keys.append((i,bins))
            cells.update(bins)
            self.evidence.append(dict(point=i,**result))
        # Conservatively cap the total influence of shared tracks in a cell.
        for i,bins in keys:
            self.sigma[i]*=math.sqrt(max(cells[k] for k in bins))
        self.counts=dict(Counter(self.reason))
        if self.active.sum()<3:
            raise ValueError("不足 3 个同名点有可靠的跨轨高程支撑。请核对点集、缓冲距离和同名点分布")

    def remove_unstable(self):
        if not self.outside.any():
            return False
        for i in np.flatnonzero(self.outside):
            self.reason[i]="left_support"
        self.active[self.outside]=False
        self.sigma[self.outside]=np.inf
        self.outside[:]=False
        self.counts=dict(Counter(self.reason))
        if self.active.sum()<3:
            raise ValueError("相机调整后缺少稳定高程支撑，请补充多轨控制或检查地形")
        return True

    def heights(self,xy):
        move=xy-self.origin
        beyond=self.active&(np.linalg.norm(move,axis=1)>self.clearance)
        if np.any(beyond):
            self.outside |= beyond
            raise OutsideSupport("迭代超出局部激光面有支撑范围")
        return self.beta[:,0]+(self.beta[:,1:]*move).sum(axis=1),self.beta[:,1:]

    def evaluate(self,points,*,strict=True):
        if strict:
            return residual(points,self.proj,self.heights)
        def available(xy):
            move=xy-self.origin
            ok=self.active&(np.linalg.norm(move,axis=1)<=self.clearance)
            return np.where(ok,self.beta[:,0]+(self.beta[:,1:]*move).sum(axis=1),np.nan),self.beta[:,1:]
        return residual(points,self.proj,available)
