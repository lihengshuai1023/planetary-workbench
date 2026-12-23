"""Native translational bundle with an optional scalar terrain residual.

Adapted from the user's bounded three-camera experiment. Arbitrary sparse
tracks, per-measure covariance, fixed datum camera and 3x3 landmark blocks.
The active camera model is always pi(P - t), C' = C + t. Only explicit
survey observations can introduce horizontal constraints.
"""
from collections import Counter
import csv
import itertools
import json
import math
import os
from pathlib import Path
import sys

import numpy as np

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import height_ground as ground
    from height_native import Cameras
    from height_surface import ControlSurface,OutsideSupport,R
else:
    from . import height_ground as ground
    from .height_native import Cameras
    from .height_surface import ControlSurface,OutsideSupport,R


def norm(v):
    return np.linalg.norm(v,axis=-1)


def stats(values):
    a=np.asarray(values)
    a=a[np.isfinite(a)]
    if not len(a):
        return {"n":0}
    return dict(n=len(a),rmse=float(np.sqrt(np.mean(a*a))),bias=float(a.mean()),
                median=float(np.median(a)),p90=float(np.percentile(np.abs(a),90)),
                maximum=float(np.max(np.abs(a))))


def total(n,indices,values):
    out=np.zeros((n,*values.shape[1:]))
    np.add.at(out,indices,values)
    return out


def initialization(fit,nominal,rays,layout,opts):
    """Keep nominal triangulations for audit. Never alter measured pixels."""
    if opts.get("seed","rays")=="rays":
        return nominal.copy(),None
    if opts["seed"]!="shape":
        raise ValueError("未知平差初值")
    start=np.array([p["start_xyz"] for p in fit],dtype=float)
    if (start.shape!=nominal.shape or not np.isfinite(start).all() or
            np.any(np.abs(norm(start)-R)>=25000.)):
        raise ValueError("形状面初值无效，请复核月面框架")
    start[layout.single]=nominal[layout.single]
    C,d=rays[:,:3],rays[:,3:]
    diff=start[layout.track]-C
    along=(diff*d).sum(axis=1)
    if (along<=0.).any():
        raise ValueError("形状面初值在相机后方，请检查视线和坐标")
    # A robust transverse translation aligns each camera with the
    # pre-adjustment intersections. No unobservable range shift is seeded.
    cross=diff-along[:,None]*d
    seed=np.zeros((layout.k+1,3))
    for j in layout.free:
        use=(layout.scene==j)&~layout.single[layout.track]
        if not use.any():
            continue
        u=d[use].mean(axis=0)
        if norm(u)<1.e-7:
            raise ValueError("形状面初始化缺少稳定的相机方向")
        u/=norm(u)
        shift=np.median(cross[use],axis=0)
        seed[j]=shift-u*(shift@u)
        if layout.directions is not None:
            w=layout.directions[j]
            seed[j]-=w*(seed[j]@w)
        if norm(seed[j])>opts["camera_limit_m"]:
            raise ValueError(f"组内第 {j+1} 景形状面初始改正 {norm(seed[j]):.2f} 米超过相机上限 {opts['camera_limit_m']:g} 米。请核查桥接与姿轨")
    return start,seed


def triangulate(rays,track,n,strict=True):
    if not np.isfinite(rays).all() or np.any(np.abs(norm(rays[:,3:])-1)>1e-6):
        raise ValueError("相机射线缺失或方向向量未归一化，请检查量测范围和相机")
    centre,unit=rays[:,:3],rays[:,3:]
    projector=np.eye(3)-unit[:,:,None]*unit[:,None,:]
    matrix=total(n,track,projector)
    rhs=total(n,track,(projector@centre[:,:,None]))
    condition=np.linalg.cond(matrix)
    ok=condition<1e10
    points=np.full((n,3),np.nan)
    points[ok]=np.linalg.solve(matrix[ok],rhs[ok])[:,:,0]
    ok &= np.abs(norm(points)-R)<25000
    ok[np.unique(track[np.sum((points[track]-centre)*unit,axis=1)<=0])]=False
    points[~ok]=np.nan
    if strict and not ok.all():
        first=int(np.flatnonzero(~ok)[0])
        raise ValueError(f"拟合地物序号 {first+1} 射线交会退化或远离月面。请复核原像坐标和视向")
    return points,condition


def whitening(sigma):
    sx,sy,rho=sigma.T
    if (not np.isfinite(sigma).all() or min(sx.min(),sy.min())<=0 or np.abs(rho).max()>=1):
        raise ValueError("量测协方差无效，请检查像元标准差和相关系数")
    mat=np.zeros((len(sx),2,2))
    mat[:,0,0]=1/sx
    mat[:,1,1]=1/sy/np.sqrt(1-rho**2)
    mat[:,1,0]=-rho/sx/np.sqrt(1-rho**2)
    return mat


def robust(distance,delta):
    return (np.minimum(1.,delta/np.maximum(distance,1e-30)),
            np.where(distance<=delta,.5*distance**2,delta*(distance-.5*delta)).sum())


def displacement_limits(t,delta,opts):
    violations=[]
    for kind,vectors,key in [("camera",t,"camera_limit_m"),("point",delta,"point_limit_m")]:
        lengths=norm(vectors)
        idx=int(np.argmax(lengths))
        if lengths[idx]>opts[key]:
            violations.append(dict(kind=kind,index=idx,candidate_m=float(lengths[idx]),limit_m=opts[key]))
    return violations


def explain(summary,request):
    """Identify observed blockers without guessing which measurement is wrong."""
    if summary["status"]=="converged":
        return ""
    opts=request["params"]
    reason=summary.get("last_rejection",{})
    name=reason.get("reason")
    text=[]
    for item in reason.get("violations",[]):
        i=item["index"]
        if item["kind"]=="camera":
            who=request["labels"][i] if "labels" in request else f"组内第 {i+1} 景"
            what="相机总平移"
        else:
            who="地物 "+str(request["fit"][i]["id"])
            what="地物移动"
        text.append(f"第 {reason['iteration']} 次迭代，{who} 的{what}试算值 {item['candidate_m']:.3f} 米超过上限 {item['limit_m']:g} 米，该步已拒绝。")
    if name=="outside":
        text.append(f"有 {reason['outside']} 个地物试算时越出多轨支撑范围，请检查光斑分布和连接点位置，必要时补充外围控制。")
    elif name=="projection":
        text.append("部分拟合地物无法回投，请检查相机视向与原图量测。")
    elif name=="nonfinite":
        text.append("计算出现无效数值，请核对控制点坐标系和量测标准差。")
    if text:
        if name in ("displacement_limit","outside"):
            text.append("先核查桥接边和相机姿轨。")
            if opts.get("motion","xyz")=="xyz":
                text.append("若沿视线方向缺少约束，可试用视线垂面平移。")
            if opts.get("seed","rays")=="rays":
                text.append("有可靠共同地形时可改用形状面交点初值。")
    elif summary["status"]=="iteration_limit":
        text.append("已用完迭代次数，请检查量测与支撑，在目标函数仍稳定下降时可增加迭代次数。")
    else:
        text.append("目标函数停滞，低阻尼试算仍有明显改正。请复核弱交会和跨景连接，补充不同视向的量测。")
    return "".join(text)


class Layout:
    """Sparse Schur structure, O(measures) working storage for short tracks."""
    def __init__(self,track,scene,ncam,anchor,single_xyz=()):
        self.n=int(track.max())+1
        self.track=track
        self.scene=scene
        self.free=np.delete(np.arange(ncam),anchor)
        self.k=ncam-1
        self.basis=None
        self.directions=None
        self.single=np.zeros(self.n,dtype=bool)
        self.single[list(single_xyz)]=True
        if np.any(np.bincount(track)<2-self.single) or len(np.unique(track*ncam+scene))!=len(track):
            raise ValueError("同名点需要至少两景且每景只能有一个量测")
        self.idx=np.flatnonzero(scene!=anchor)
        self.pt=track[self.idx]
        self.cam=scene[self.idx]-(scene[self.idx]>anchor)
        # For each camera j store row pairs (a,b) contributing H_ja P^-1 H_bk.
        # Reuse the pattern across LM trials, ignoring the held camera.
        grid=np.full((self.n,self.k),-1,dtype=np.int32)
        grid[self.pt,self.cam]=np.arange(len(self.pt))
        self.blocks=[]
        for j in range(self.k):
            a=np.flatnonzero(self.cam==j)
            rows=grid[self.pt[a]]
            u,v=np.where(rows>=0)
            b=rows[u,v]
            self.blocks.append((a[u],b,v))

    def use_transverse(self,rays):
        """Freeze one translation plane per free camera, from fit rays only.

        Ground points keep their three unknowns. The physical translation
        exported to ASP always has three Moon-fixed components.
        """
        d=total(self.k+1,self.scene,rays[:,3:])
        if (not np.isfinite(d).all() or np.any(norm(d)<1.e-5)):
            raise ValueError("相机缺少可用的拟合视线，无法建立垂直于视线的平移平面")
        self.directions=d/norm(d)[:,None]
        n=self.directions[self.free]
        aux=np.eye(3)[np.abs(n).argmin(axis=1)]
        u=np.cross(n,aux)
        u/=norm(u)[:,None]
        v=np.cross(n,u)
        T=np.zeros((self.k,3,self.k,2))
        block=np.arange(self.k)
        T[block,:,block,:]=np.stack([u,v],axis=2)
        self.basis=T.reshape(3*self.k,2*self.k)

    def normal(self,B,r,height_B=None,height_r=None):
        BT=B.transpose(0,2,1)
        block=BT@B
        g=(BT@r[:,:,None])[:,:,0]
        Hpp=total(self.n,self.track,block)
        gp=total(self.n,self.track,g)
        if height_B is not None:
            Hpp+=height_B[:,:,None]*height_B[:,None,:]
            gp+=height_B*height_r[:,None]
        Hcc=total(self.k,self.cam,block[self.idx])
        gc=-total(self.k,self.cam,g[self.idx])
        return Hpp,Hcc,-block[self.idx],gp,gc

    def reduced(self,normal,lam):
        hp,hc,cross,gp,gc=normal
        def damp(m):
            return m+np.eye(3)*lam*np.maximum(m.diagonal(axis1=1,axis2=2)[:,None,:],1e-10)
        inv=np.linalg.inv(damp(hp))
        left=cross.transpose(0,2,1)@inv[self.pt]
        g=gc-total(self.k,self.cam,(left@gp[self.pt,:,None])[:,:,0])
        S=np.zeros((self.k,self.k,3,3))
        S[np.arange(self.k),np.arange(self.k)]=damp(hc)
        for j,(a,b,v) in enumerate(self.blocks):
            S[j]-=total(self.k,v,left[a]@cross[b])
        S=S.transpose(0,2,1,3).reshape(3*self.k,3*self.k)
        return .5*(S+S.T),g.ravel(),inv

    def step(self,normal,lam):
        S,g,inv=self.reduced(normal,lam)
        if self.basis is None:
            dc=-np.linalg.solve(S,g).reshape(-1,3)
        else:
            T=self.basis
            dc=-(T@np.linalg.solve(T.T@S@T,T.T@g)).reshape(-1,3)
        cross=normal[2]
        right=normal[3]+total(self.n,self.pt,(cross@dc[self.cam,:,None])[:,:,0])
        dp=-(inv@right[:,:,None])[:,:,0]
        return dc,dp

    def diagnostics(self,normal):
        S,g,_=self.reduced(normal,0.)
        extra={}
        if self.basis is not None:
            full=np.linalg.eigvalsh(S)
            extra["xyz"]=dict(columns=len(S),rank=int(np.sum(full>full[-1]*1.e-11)),
                       condition=float(full[-1]/full[0]) if full[0]>0 else None)
            S=self.basis.T@S@self.basis
            g=self.basis.T@g
        values,vec=np.linalg.eigh(S)
        hi=values[-1]
        rank=int(np.sum(values>hi*1.e-11))
        k=len(S)
        pc=float(np.max(np.linalg.cond(normal[0])))
        weak=vec[:,0] if self.basis is None else self.basis@vec[:,0]
        return dict(rank=rank,columns=k,point_condition=pc,
                    condition=float(hi/values[0]) if values[0]>0 else None,
                    minimum=float(values[0]),maximum=float(hi),gradient=float(norm(g)),
                    observable=bool(rank==k and pc<1e10),
                    weak_direction=weak.reshape(-1,3).tolist(),**extra)


class Bundle:
    def __init__(self,cam,layout,obs,sigmas,surface,opts,survey=None):
        self.survey=survey
        self.cam=cam
        self.L=layout
        self.obs=obs
        self.W=whitening(sigmas)
        self.surface=surface
        self.opts=opts
        self.start_translation=None

    def project(self,points,t,step=0):
        q=self.cam.evaluate("D" if step else "P",self.L.scene,
                    points[self.L.track]-t[self.L.scene],step)
        if not np.isfinite(q).all():
            raise ValueError("存在无法回投的拟合地物，请复核视向、原始量测及相机")
        return q[:,:2],q[:,2:].reshape(-1,3,2).transpose(0,2,1) if step else None

    def linearize(self,points,t,enabled,step=0):
        pred,J=self.project(points,t,step)
        r=(self.W@(pred-self.obs)[:,:,None])[:,:,0]
        if not enabled:
            r[self.L.single[self.L.track]]=0.
        weight,objective=robust(norm(r),self.opts["huber"])
        if not enabled:
            weight[self.L.single[self.L.track]]=0.
        hB=hr=None
        if enabled:
            h,grad=self.surface.evaluate(points)
            h=h/self.surface.sigma
            hw,loss=robust(np.abs(h),self.opts["height_huber"])
            objective+=loss
            if step:
                hB=grad*(np.sqrt(hw)/self.surface.sigma)[:,None]
                hr=h*np.sqrt(hw)
        blocks=None
        if step:
            B=self.W@J
            blocks=self.L.normal(B*np.sqrt(weight)[:,None,None],r*np.sqrt(weight)[:,None],hB,hr)
            if not enabled:
                # In the image-only baseline a lone view supplies no metric
                # information. Remove its rows entirely and pin only the
                # resulting unused point slot, with zero camera coupling.
                blocks[0][self.L.single]=np.eye(3)
        if enabled and self.survey is not None:
            objective+=self.survey.accumulate(points,blocks,self.opts["ground_huber"],robust)
        return float(objective),blocks,pred

    def assess(self,points,t,enabled):
        step=self.opts["diff_m"]
        items=[]
        for h in (.5*step,step,2*step):
            normal=self.linearize(points,t,enabled,h)[1]
            items.append(dict(diff_m=h,**self.L.diagnostics(normal)))
        eig=[k["minimum"] for k in items]
        for i in items:
            i["dominant_camera"]=int(self.L.free[np.argmax(norm(np.array(i["weak_direction"])))])
        return dict(steps=items,stable=bool(all(v["observable"] for v in items) and
                            min(eig)>0 and max(eig)/min(eig)<1.5))

    def solve(self,initial,enabled,progress=lambda *args:None):
        opts=self.opts
        P=initial.copy()
        t=np.zeros((self.L.k+1,3))
        if self.start_translation is not None:
            t[:]=self.start_translation
        lam=1.e-3
        status="iteration_limit"
        termination=None
        history=[]
        limits=Counter()
        last_rejection=None
        blocked_points=None
        first=None
        for i in range(opts["max_iterations"]):
            cost,normal,pred=self.linearize(P,t,enabled,opts["diff_m"])
            if first is None:
                first=cost
            progress(i,enabled,cost)
            accepted=False
            trials=[]
            for j in range(12):
                dc,dp=self.L.step(normal,lam)
                ct=t.copy()
                ct[self.L.free]+=dc
                cp=P+dp
                step_t=float(np.linalg.norm(dc))
                step_p=float(norm(dp).max())
                reason=None
                trial=None
                violations=[]
                if not np.isfinite(cp).all() or not np.isfinite(ct).all():
                    reason="nonfinite"
                elif (violations:=displacement_limits(ct,cp-initial,opts)):
                    reason="displacement_limit"
                else:
                    try:
                        # A long rejected trial must not cause good constraints
                        # to be removed much later for an unrelated failure.
                        self.surface.outside[:]=False
                        trial=self.linearize(cp,ct,enabled)[0]
                    except OutsideSupport:
                        reason="outside"
                    except ValueError:
                        reason="projection"
                if reason:
                    limits[reason]+=1
                    last_rejection=dict(iteration=i+1,reason=reason,violations=violations)
                    if reason=="outside":
                        blocked_points=self.surface.outside.copy()
                        last_rejection["outside"]=int(self.surface.outside.sum())
                accepted=bool(trial is not None and trial<cost)
                trials.append(dict(damping=lam,cost=trial,accepted=accepted,reason=reason,dt_m=step_t,dp_m=step_p))
                if accepted:
                    P,t=cp,ct
                    lam=max(lam/3,1.e-9)
                    break
                lam*=10
            history.append(dict(iteration=i+1,cost=cost,trials=trials))
            relative=(cost-trial)/max(1,cost) if accepted else 0.
            if not accepted or (relative<opts["tolerance"] and step_t<.001 and step_p<.01):
                # A step smothered by damping (e.g. at the edge of a convex
                # hull) must not count as convergence. Check the undamped
                # gradient and a lightly damped step independently.
                end=self.linearize(P,t,enabled,opts["diff_m"])[1]
                free_t,free_p=self.L.step(end,1.e-9)
                history[-1]["probe"]=[float(norm(free_t).max()),float(norm(free_p).max()),
                        float(np.linalg.norm(end[3])),float(np.linalg.norm(end[4]))]
                tight=float(norm(free_t).max())<.02 and float(norm(free_p).max())<.1
                if tight:
                    status="converged"
                    termination="small_undamped_step"
                    break
                if any(v["reason"] for v in trials):
                    status="blocked"
                    break
                # A native linescan inversion has finite numerical resolution.
                # Test the predicted decrease *without* LM damping, across
                # three differentiation scales. Require a physically small
                # step as well as the requested relative cost tolerance.
                estimates=[]
                for h in (opts["diff_m"]*.5,opts["diff_m"],opts["diff_m"]*2.):
                    linear=end if h==opts["diff_m"] else self.linearize(P,t,enabled,h)[1]
                    d,e=self.L.step(linear,0.)
                    gain=-.5*float(np.sum(d*linear[4])+np.sum(e*linear[3]))
                    estimates.append(dict(diff_m=h,gain=gain,dt_m=float(norm(d).max()),dp_m=float(norm(e).max())))
                history[-1]["stationarity"]=estimates
                if all(0<=v["gain"]<=opts["tolerance"]*max(1.,cost)
                       and max(v["dt_m"],v["dp_m"])<min(.1,opts["diff_m"]/4) for v in estimates):
                    status="converged"
                    termination="linearized_tolerance"
                    break
                if not accepted or lam>1e4:
                    status="stalled"
                    break
        final,normal,pred=self.linearize(P,t,enabled,opts["diff_m"])
        diag=self.L.diagnostics(normal)
        dh=self.surface.evaluate(P,strict=False)[0]
        dh[~self.surface.active]=np.nan
        residual=pred-self.obs
        if not enabled:
            residual[self.L.single[self.L.track]]=np.nan
        down=norm((self.W@residual[:,:,None])[:,:,0])>opts["huber"]
        summary=dict(enabled=enabled,status=status,termination=termination,iterations=len(history),initial=first,objective=final,
                     history=history,observability=diag,translation_m=t.tolist(),limits=dict(limits),
                     shift_max_m=float(norm(P-initial).max()),fit_pixel=stats(norm(residual)),
                     height=stats(dh),downweighted=int(down.sum()),
                     height_downweighted=int(np.sum(np.abs(dh)/self.surface.sigma>opts["height_huber"])) if enabled else 0)
        if last_rejection:
            summary["last_rejection"]=last_rejection
            if (last_rejection["reason"]=="outside" and status!="converged"
                    and last_rejection["iteration"]>=len(history)-1):
                self.surface.outside[:]=blocked_points
        return dict(summary=summary,xyz=P,t=t,residual=residual,dh=dh)


def common_height(first,second):
    mask=np.isfinite(first["dh"])&np.isfinite(second["dh"])
    return dict(unconstrained=stats(first["dh"][mask]),constrained=stats(second["dh"][mask]))

def third_view(cam,triplets,solutions,writer=None):
    """Predict a third held image without refitting, terrain or final laser data."""
    results=[]
    for (purpose,a,b,c),rows in sorted(triplets.items()):
        ids=[row[0] for row in rows]
        points=np.asarray([r[1:] for r in rows])
        n=len(rows)
        tindex=np.arange(n).repeat(2)
        scenes=np.tile([a,b],n)
        nominal=cam.evaluate("R",scenes,points[:,:2].reshape(-1,2))
        valid=np.isfinite(nominal.reshape(n,2,6)).all(axis=(1,2))
        dot=(nominal[::2,3:]*nominal[1::2,3:]).sum(axis=1)
        angle=np.degrees(np.arccos(np.clip(dot,-1.,1.)))
        errors=[]
        for case,t in solutions.items():
            rays=nominal.copy()
            rays[:,:3]+=t[scenes]
            P=np.full((n,3),np.nan)
            if valid.any():
                P[valid]=triangulate(rays[valid[tindex]],np.arange(valid.sum()).repeat(2),
                                      int(valid.sum()),strict=False)[0]
            use=np.isfinite(P).all(axis=1)
            total_error=np.full((n,2),np.nan)
            if use.any():
                pixel=cam.evaluate("P",np.full(use.sum(),c),P[use]-t[c])
                total_error[use]=pixel-points[use,2]
            if writer:
                for key,e,deg,q in zip(ids,total_error,angle,P):
                    vals=[deg,*q,*e,norm(e)]
                    writer.writerow([key,purpose,a,b,c,case,*[float(v) if np.isfinite(v) else "" for v in vals]])
            errors.append(norm(total_error))
        common=np.isfinite(errors).all(axis=0)
        result=dict(purpose=purpose,pair=[a,b],third=c,attempted=n,
                    degrees=stats(angle),common=int(common.sum()))
        for case,e in zip(solutions,errors):
            result[case]=dict(all=stats(e),shared=stats(e[common]))
        results.append(result)
    return results


def checks(cam,tracks,solutions):
    predictions={}
    for item in tracks:
        shots={m[0]:m[1:3] for m in item["measures"]}
        # Held multi-view tracks permit all 2→1 predictions. These
        # diagnostics do not create direct edges in the fit network.
        for a,b in itertools.combinations(sorted(shots),2):
            for c in shots:
                if c not in (a,b):
                    key=item["purpose"],a,b,c
                    predictions.setdefault(key,[]).append((item["id"],shots[a],shots[b],shots[c]))
    with open("predictions.csv","w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["point_id","group","scene_a","scene_b","third","case","angle_deg",
                         "x_m","y_m","z_m","dx_px","dy_px","error_px"])
        return third_view(cam,predictions,solutions,writer)

def json_write(path,data):
    path=Path(path)
    stage=path.with_suffix(".tmp")
    stage.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    os.replace(stage,path)


def progress(i,enabled,cost,attempt=1,removed=0):
    json_write("step.json",dict(iteration=i+1,constrained=enabled,cost=cost,attempt=attempt,removed=removed))


def run(cam,request,controls):
    """Finish both fits, freeze both sets of parameters, then open image checks."""
    opts=request["params"]
    names=request["names"]
    fit=request["fit"]
    n=len(fit)
    index=[(i,row) for i,point in enumerate(fit) for row in point["measures"]]
    track=np.array([i for i,row in index])
    scene=np.array([row[0] for i,row in index])
    obs=np.array([row[1:3] for i,row in index])
    sigmas=np.array([row[3:] for i,row in index])
    single=[i for i,item in enumerate(fit) if len(item["measures"])==1 and
            (item.get("ground") or {}).get("kind")=="xyz"]
    layout=Layout(track,scene,len(names),request["anchor"],single)
    rays=cam.evaluate("R",scene,obs)
    if opts.get("motion")=="transverse":
        layout.use_transverse(rays)
    initial,conditions=triangulate(rays,track,n,strict=False)
    for i in single:
        initial[i]=ground.xyz(fit[i]["ground"])
    invalid=~np.isfinite(initial).all(axis=1)
    if invalid.any():
        name=fit[int(np.flatnonzero(invalid)[0])]["id"]
        raise ValueError(f"地物 {name} 射线交会退化或远离月面。请复核原像坐标和视向")
    nominal=initial
    initial,start_translation=initialization(fit,nominal,rays,layout,opts)
    survey=ground.Survey(fit) if any(p.get("ground") for p in fit) else None
    exclude=set(survey.idx[survey.h]) if survey else set()
    surface=(ControlSurface(initial,request["proj"],controls,opts,exclude) if controls is not None
             else ground.NoTerrain(n))
    bundle=Bundle(cam,layout,obs,sigmas,surface,opts,survey)
    bundle.start_translation=start_translation
    baseline=bundle.solve(initial,False,progress)
    first=bundle.assess(baseline["xyz"],baseline["t"],False)
    omitted=[]
    for attempt in range(4):
        dropped=sum(map(len,omitted))
        enabled=bundle.solve(initial,True,lambda i,e,c:progress(i,e,c,attempt+1,dropped))
        info=enabled["summary"]
        last=info.get("last_rejection",{})
        if (info["status"]=="converged" or last.get("reason")!="outside" or
                not surface.outside.any() or attempt==3):
            break
        # Keep support fixed throughout one solve. When a trial would
        # leave its measured patch, refit from the *same* start without
        # those scalar constraints. All image observations are retained.
        omitted.append([fit[i]["id"] for i in np.flatnonzero(surface.outside)])
        surface.remove_unstable()
    final=bundle.assess(enabled["xyz"],enabled["t"],True)
    for report in [baseline["summary"],info]:
        report["diagnosis"]=explain(report,request)
    if info["status"]!="converged":
        raise ValueError(f"有约束平移解未收敛（{info['iterations']} 次迭代）。"+info["diagnosis"])
    if not final["stable"]:
        worst=min(final["steps"],key=lambda step:step["minimum"])
        i=worst["dominant_camera"]
        label=request["labels"][i] if "labels" in request else f"组内第 {i+1} 景"
        raise ValueError(f"有约束解存在秩亏或差分不稳定（秩 {worst['rank']}/{worst['columns']}）。请优先复核 {label}，补充不同视向和跨轨支撑")
    # Use only evidence that remained available throughout the final
    # optimization, even for the unconstrained comparison.
    for result in [baseline,enabled]:
        result["dh"][~surface.active]=np.nan
        result["summary"]["height"]=stats(result["dh"])
    shifts=dict(nominal=np.zeros_like(enabled["t"]),unconstrained=baseline["t"],constrained=enabled["t"])
    target=opts["apply"]
    if target=="unconstrained" and (not first["stable"] or baseline["summary"]["status"]!="converged"):
        raise ValueError("无约束对照解不稳定，仅可作为诊断。"+baseline["summary"]["diagnosis"]+"请改用已核验的有约束解或补充更多视向。")
    np.savez_compressed("fitted.npz",initial=initial,nominal=nominal,fit_track=track,fit_scene=scene,fit_xy=obs,
          sigma_xy=sigmas,used=surface.active,sigma_h=surface.sigma,plane=surface.beta,clearance=surface.clearance,
          **{prefix+"_"+key:result[key] for prefix,result in (("free",baseline),("height",enabled))
             for key in ("t","xyz","residual","dh")})
    if target=="unconstrained" and single:
        raise ValueError("单景三维地控只进入有约束解，请选有约束相机")
    t=shifts[target]
    selected=enabled if target=="constrained" else baseline
    cam.write(t)
    check=cam.evaluate("A",scene,selected["xyz"][track])
    back=cam.evaluate("B",scene,obs)
    err=norm(check-obs-selected["residual"])
    centre=norm(back[:,:3]-rays[:,:3]-t[scene])
    direction=norm(back[:,3:]-rays[:,3:])
    if not (err.max()<1.e-6 and centre.max()<1.e-6 and direction.max()<1.e-9):
        raise ValueError("ASP 改正文件回读与求解相机不符，不能启用")
    verify=[dict(projections=int((scene==k).sum()),error_px=float(err[scene==k].max()),
                error_m=float(centre[scene==k].max()),direction=float(direction[scene==k].max()))
                for k in range(len(names))]
    support={rec["point"]:rec for rec in surface.evidence}
    with open("height.csv","w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["point_id","support","orbits","inliers","sigma_m","scatter_m","clearance_m",
                         "ray_condition","unconstrained_dh_m","constrained_dh_m","dx_m","dy_m","dz_m"])
        for i,point in enumerate(fit):
            item=support.get(i,{})
            writer.writerow([point["id"],surface.reason[i]," ".join(map(str,item.get("orbits",[]))),
                    item.get("shots"),surface.sigma[i] if surface.active[i] else "",item.get("scatter"),
                    item.get("clearance"),"" if layout.single[i] else conditions[i],*[r["dh"][i] if np.isfinite(r["dh"][i]) else ""
                                                         for r in (baseline,enabled)],*(selected["xyz"][i]-initial[i])])
    with open("native.csv","w",encoding="utf-8",newline="") as f:
        writer=csv.writer(f)
        for (i,row),(dx,dy) in zip(index,selected["residual"]):
            writer.writerow([fit[i]["id"],row[0],*row[1:3],dx,dy])
    details=dict(algorithm="survey-translation-v1" if survey else "body-fixed-translation-v1",apply=target,
            unconstrained=baseline["summary"],constrained=enabled["summary"],
            free_test=first,height_test=final,common=common_height(baseline,enabled),
            supported=surface.counts,removed=omitted,verified=verify)
    if layout.directions is not None:
        details.update(motion="transverse",mean_look=layout.directions.tolist())
    if start_translation is not None:
        details.update(seed="shape",seed_translation_m=start_translation.tolist(),
                       seed_to_nominal_m=stats(norm(initial-nominal)))
    json_write("fit.json",details)
    held=json.loads(Path("held.json").read_text(encoding="utf-8"))
    details["third_view"]=checks(cam,held,shifts)
    details["survey"]=ground.evaluate(cam,fit,held,shifts,{"constrained":enabled,"unconstrained":baseline},
                                      initial,triangulate,stats)
    return details


def main():
    request=json.loads(Path("measurements.json").read_text(encoding="utf-8"))
    controls=np.load("../control.npy",mmap_mode="r",allow_pickle=False) if request["proj"] else None
    with Cameras(Path("../height_camera").resolve(),request["names"]) as cam:
        report=run(cam,request,controls)
    json_write("answer.json",report)


if __name__=="__main__":
    try:
        main()
    except (ValueError,RuntimeError,np.linalg.LinAlgError) as exc:
        message=("法方程退化。请核实同名点、视向和地控分布，补充不同方向的量测。"
                 if isinstance(exc,np.linalg.LinAlgError) else str(exc))
        json_write("failure.json",{"message":message})
        raise
