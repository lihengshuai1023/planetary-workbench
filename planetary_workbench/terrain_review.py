"""Recheck weighted DEM conflict candidates against their frozen evidence.

Only an explicitly chosen instrument's strong candidates may enter the final
surface. We never edit the original decisions, pure stereo, or model layers.
"""
import numpy as np

if __package__:
    from . import production_raster as geo,terrain_raster as tr,terrain_weighting as tw
else:
    import production_raster as geo
    import terrain_raster as tr
    import terrain_weighting as tw


SOURCE={"nac":6,"shadowcam":7}
REVIEWED=4  # independent of interpolation (1), LOLA (2), and their union (3)
ROLES=("candidate","decision","nac","shadowcam","nac_reason","shadowcam_reason",
       "risks","stereo","source","fill","product","support","valid_pairs")


def open_layers(files,grid):
    layers={k:tr.aligned(files[k],grid) for k in ROLES}
    for k in ("candidate","nac","shadowcam","product","stereo"):
        ds=layers[k]
        if ds.GetMetadataItem("HEIGHT_REFERENCE")!="sphere_1737400" or ds.GetRasterBand(1).GetUnitType()!="m":
            raise ValueError("冲突证据缺少可核验的月球高程基准与单位")
    return layers


def selected(layers,win,area,op):
    def raw(key):
        return layers[key].ReadAsArray(*win)
    sensor=op["sensor"]
    other="nac" if sensor=="shadowcam" else "shadowcam"
    risks=raw("risks")
    conflict=area&((risks&4)!=0)
    code=tw.DECISIONS["candidate_"+sensor]
    nominated=conflict&(raw("decision")==code)
    candidate,known=geo.pixels(layers["candidate"],win)
    z,ok=geo.pixels(layers[sensor],win)
    peer,both=geo.pixels(layers[other],win)
    _,stereo=geo.pixels(layers["stereo"],win)
    final,present=geo.pixels(layers["product"],win)
    source,fill=raw("source"),raw("fill")
    # A mark by itself never authorises promotion. Require agreement with
    # the actual per-sensor height, quality screens and pure-stereo absence.
    peer_bad=sum(tw.REASONS[k] for k in ("geometry","incomplete","registration"))
    supported=(known&ok&both&~stereo&(raw("support")==0)&(raw("valid_pairs")==0)&
               (candidate==z)&(np.abs(z)<=25000)&(np.abs(peer)<=25000)&
               (raw(sensor+"_reason")==0)&((raw(other+"_reason")&peer_bad)==0)&
               ((risks&(1|2|8|32|128))==0))
    accepted=area&(source==SOURCE[sensor])
    approved=nominated&supported&(fill==REVIEWED)&present&(final==candidate)
    if np.any(accepted&~approved) or np.any(nominated&~supported):
        raise ValueError("冲突候选与分源值、风险或支撑记录不一致，请返回原版重新核查")
    pending=nominated&~present&(source==0)&(fill==0)
    if np.any(nominated&~(accepted|pending)):
        raise ValueError("候选格已有其他高程或来源，未执行覆盖")
    use=pending if op["action"]=="accept" else accepted
    delta=z.astype(float)-peer.astype(float)
    return use,candidate,delta,conflict,nominated,accepted


def preview(req):
    if __package__:
        from . import result_raster as rr
    else:
        import result_raster as rr
    g,op=req["grid"],req["operation"]
    if not set(ROLES)<=set(req["layers"]):
        raise ValueError("缺少原版双源冲突证据层，请重新检查完整融合")
    layers=open_layers(req["layers"],g)
    x,y,w,h=op["window"]
    result=dict(sensor=op["sensor"],action=op["action"],area=0,conflicts=0,
                nominated=0,accepted=0,change=0,maximum=None)
    for j in range(y,y+h,384):
        for i in range(x,x+w,384):
            win=(i,j,min(384,x+w-i),min(384,y+h-j))
            area=rr.area_for(g,win)
            use,z,d,conflict,nominated,accepted=selected(layers,win,area,op)
            for name,mask in (("area",area),("conflicts",conflict),("nominated",nominated),
                              ("accepted",accepted),("change",use)):
                result[name]+=int(mask.sum())
            if use.any():
                r,c=np.unravel_index(np.argmax(np.where(use,np.abs(d),-1.)),use.shape)
                if not result["maximum"] or abs(d[r,c])>abs(result["maximum"]["difference_m"]):
                    result["maximum"]=dict(column=i+int(c),row=j+int(r),height_m=float(z[r,c]),
                                           difference_m=float(d[r,c]))
    return result
