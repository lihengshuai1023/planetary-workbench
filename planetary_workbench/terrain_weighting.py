"""Experimental cross-camera weighting. Inputs are screened, co-registered DEMs.

This kernel never reads laser observations. A frozen prior changes only
relative weights of already agreeing sources. Conflict candidates never become
measurements or gap fills.
"""
import math
import warnings

import numpy as np


VERSION = "local_plane_v1"
DECISIONS = {"unmodified":0, "local":1, "baseline":2, "unresolved":3,
             "candidate_nac":4, "candidate_shadowcam":5, "review_nac":6, "review_shadowcam":7}
REASONS = {"geometry":1, "missing":2, "few_points":4, "edge":8, "lr":16, "ray":32,
           "scatter":64, "local":128, "spike":256, "support":512, "dispersion":1024,
           "single_pair":2048, "pair_disagreement":4096, "incomplete":8192, "registration":16384}
SPECS = (("decision","weight-decision","weight_decision",""),
         ("candidate","conflict-candidate","candidate_height","m"),
         ("nac_reason","NAC-evidence","weight_evidence",""),
         ("shadowcam_reason","ShadowCam-evidence","weight_evidence",""),
         ("nac_share","NAC-contribution","relative_weight","fraction"))


def registration_issues(rows, spacing, limit):
    """Require both a resolved slope diagnostic and small held-out median shift."""
    issues=[]
    for row in rows:
        status=row["status"]
        if status=="anchor":
            continue
        if status not in ("reported","adjusted","adjusted_xyz","no_improvement") or row.get("horizontal")!="estimated":
            issues.append(dict(id=row["id"],reason="registration",status=status))
            continue
        # Keep the registration fit and its independent spatial comparison together.
        stats=row["after_xyz" if status=="adjusted_xyz" else "after_vertical" if status=="adjusted" else "before"]
        tolerance=min(.2*spacing, .25*limit)
        if (not math.hypot(row["dx_m"],row["dy_m"])<=.5*spacing or
                not abs(stats["median"])<=tolerance or
                not abs(row["plane_bias_m" if status=="adjusted_xyz" else "offset_m"]+row["correction_m"])<=tolerance):
            issues.append(dict(id=row["id"],reason="displacement",status=status))
    return issues


def neighbourhood(height,core):
    """Opposing, symmetric support along four directions. Do not interpolate holes."""
    y,x=core
    a=np.pad(height.astype(float,copy=False),1,constant_values=np.nan)
    def shift(j,i):
        return a[1+j:1+j+height.shape[0],1+i:1+i+height.shape[1]][y,x]
    predictors=np.stack([.5*(shift(j,i)+shift(-j,-i)) for j,i in ((0,1),(1,0),(1,1),(1,-1))])
    count=np.isfinite(predictors).sum(axis=0)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore",message="All-NaN slice encountered",category=RuntimeWarning)
        centre=np.nanmedian(predictors,axis=0)
        mad=np.nanmedian(np.abs(predictors-centre),axis=0)
    return np.abs(height[core]-centre),mad,count


def evidence(height,core,q,sigma,angle,median,dist,points,ray,lr,scatter,risk,flags,h):
    """q already contains the edge taper. A missing direct point is quantifiable."""
    c,b,directions=neighbourhood(height,core)
    t=.2*h
    valid_sigma=np.isfinite(sigma)&(sigma>0)
    valid_geometry=valid_sigma&np.isfinite(angle)&(angle>0)&((risk&flags["unknown_geometry"])==0)
    def penalize(value):
        return np.where(np.isfinite(value)&(value>=0),value,2*t)
    factor=(np.clip((median or 0.)/np.maximum(.05*h,sigma),.5,2)**2)
    score=(q*factor/((1+(penalize(ray)/t)**2)*
           (1+(penalize(c)**2+penalize(b)**2+penalize(scatter)**2)/t**2)))
    usable=valid_geometry&np.isfinite(score)&(score>0)&bool(median)
    score=np.where(usable,score,0.)
    # In cells with zero direct returns, lack of ray / LR values is expected.
    incomplete=(~np.isfinite(points)|~np.isfinite(q)|(q<=0)|
                ((points>0)&(~np.isfinite(lr)|~np.isfinite(ray)|~np.isfinite(scatter)|
                             ((risk&flags["lr_unknown"])!=0))))
    conditions={"geometry":~valid_geometry, "missing":~np.isfinite(c)|~np.isfinite(b),
                "few_points":points<3, "edge":dist<2, "lr":lr>.5, "ray":ray>.2*h,
                "scatter":scatter>.3*h, "local":(c>.3*h)|(b>.2*h),
                "spike":(risk&flags["isolated_spike"])>0, "support":directions<3,
                "dispersion":(risk&flags["dispersion"])>0, "incomplete":incomplete}
    reasons=np.zeros(c.shape,dtype=np.uint16)
    for key,value in conditions.items():
        reasons[value]|=REASONS[key]
    weak=((points<3)|(lr>1)|(ray>.3*h)|(scatter>.5*h)|(c>.5*h)|
          conditions["spike"]|conditions["dispersion"])
    return score,reasons,weak


def _sensor(indices,values,raw,edges,limit,local):
    """Combine the scores in *existing* within-instrument contribution ratios."""
    w=raw[indices]
    live=w>0
    frac=w/np.maximum(1.e-30,w.sum(axis=0))
    score=local["score"][indices]
    measured=np.isfinite(score)&(score>0)
    reliability=(np.where(live,score,0.)*frac).sum(axis=0)
    reason=np.bitwise_or.reduce(np.where(live,local["reasons"][indices],0),axis=0)
    weak=(~live|local["weak"][indices]).all(axis=0)
    near=(~live|(local["reasons"][indices]&REASONS["edge"]>0)).all(axis=0)
    ok=(live.any(axis=0)&(~live|measured).all(axis=0)&
        ((reason&(REASONS["geometry"]|REASONS["incomplete"]))==0))
    # Repeated copies, products, or left/right representations of one
    # observation pair cannot supply the second supporting edge.
    pairs={}
    for j,i in enumerate(indices):
        pair=tuple(sorted(edges[i]))
        if pair not in pairs:
            pairs[pair]=live[j].copy()
        else:
            pairs[pair]|=live[j]
    distinct=sum(pairs.values())
    if len(indices)>1:
        maximum=np.max(np.where(live,values[indices],-np.inf),axis=0)
        minimum=np.min(np.where(live,values[indices],np.inf),axis=0)
        spread=np.where(distinct>1,maximum-minimum,0.)
        # Twice the unscaled MAD reduces to the pair difference for two.
        if len(indices)>2:
            good=np.where(live,values[indices],np.nan)
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="All-NaN slice encountered", category=RuntimeWarning)
                centre=np.nanmedian(good,axis=0)
                mad=np.nanmedian(np.abs(good-centre),axis=0)
            deviation=np.where(distinct>2,2*mad,spread)
        else:
            deviation=spread
        reliability/=1+(deviation/(.4*local["spacing"]))**2
        reason[spread>limit*.25]|=REASONS["pair_disagreement"]
    strong=ok&(reason==0)
    reason[distinct==1]|=REASONS["single_pair"]
    return dict(score=reliability,reason=reason,strong=strong,multiple=distinct>=2,
                weak=weak,near=near,valid=ok,ratios=frac)


def adjust(values,raw,heights,edges,sensors,limit,conflict,flags,local):
    """Change raw weights only in mutually consistent, supported overlaps."""
    out=np.zeros(conflict.shape,dtype="u1")
    candidate=np.full(conflict.shape,np.nan)
    idx={sensor:[j for j,s in enumerate(sensors) if s==sensor] for sensor in ("nac","shadowcam")}
    out[conflict]=DECISIONS["unresolved"]
    both=np.isfinite(heights["nac"])&np.isfinite(heights["shadowcam"])
    out[both&~conflict]=DECISIONS["baseline"]
    diagnostics=dict(decision=out,candidate=candidate)
    if not local["enabled"]:
        reason="registration" if any(i["reason"] in ("registration","displacement")
                                     for i in local.get("issues",())) else "incomplete"
        for sensor in idx:
            diagnostics[sensor+"_reason"]=np.where(both,REASONS[reason],0)
        return diagnostics
    info={sensor:_sensor(indices,values,raw,edges,limit,local) for sensor,indices in idx.items()}
    nac,sc=info["nac"],info["shadowcam"]
    allowed=both&nac["valid"]&sc["valid"]&((flags&(1|2|8))==0)
    p=local["prior"]
    left=p*nac["score"]
    right=(1.-p)*sc["score"]
    denom=left+right
    apply=allowed&~conflict&np.isfinite(denom)&(denom>1.e-30)
    out[apply]=DECISIONS["local"]
    for sensor,score,other in (("nac",left,sc),("shadowcam",right,nac)):
        group=info[sensor]
        share=np.divide(score,denom,out=np.zeros_like(denom),where=apply)
        for i,ratio in zip(idx[sensor],group["ratios"],strict=True):
            raw[i,apply]=ratio[apply]*share[apply]
        possible=allowed&conflict&group["strong"]
        proposed=possible&group["multiple"]&other["weak"]
        review=possible&~proposed&(other["weak"]|(other["near"]&group["multiple"]))
        out[review]=DECISIONS["review_"+sensor]
        out[proposed]=DECISIONS["candidate_"+sensor]
        candidate[proposed]=heights[sensor][proposed]
        diagnostics[sensor+"_reason"]=np.where(both,group["reason"],0)
    return diagnostics

