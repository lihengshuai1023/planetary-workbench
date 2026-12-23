"""Check only the two images on a proposed DOM seam, at native sampling.

The old all-view registration grid remains available for diagnosis. This
optional path starts with ONE dominant source per pixel. It can use one more
source locally only with reciprocal texture evidence. It never shifts images.
"""
import csv
from functools import lru_cache
import math
from pathlib import Path
import sys

import numpy as np
from scipy import ndimage as ndi

if __package__:
    from . import dom_model as model
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import dom_model as model


CELL=24
RADIUS=32
WIDTH=12
TAPER=3
RANGE=18
VERSION=3
PARAMS=dict(cell_px=CELL,half_window_px=RADIUS,reach_px=RANGE,max_band_px=WIDTH,taper_px=TAPER,
            contrast=.35,gradient=.4,spread=.32,detail_primary=True,full_search_support=True)
CODES=dict(outside=0,passed=1,unknown=2,displaced=3,polarity=4,unsupported=5,
           appearance=6,manual=7,prior_risk=8,edge=9,illumination=10)
SPECS=(("partner","seam-partner","source",""),("seam_code","seam-check","seam_check",""),
       ("seam_shift","seam-shift","seam_shift","px"),("seam_gradient","seam-gradient","seam_gradient","relative"),
       ("all_views","all-views","relative_registration",""))


def coherence(a,b,match):
    """Contrast and signed gradient correlation after a reciprocal match.

    Reject contrast reversal even if unsigned edges give a sharp peak. The
    interpolated patch is used only to score evidence, never as image data.
    """
    r,c=match["row"],match["column"]
    rows,cols=np.mgrid[r-10:r+11,c-10:c+11]
    def features(z,dy,dx):
        im=ndi.gaussian_filter(z,.8)
        parts=(im-ndi.gaussian_filter(im,2.5),ndi.sobel(im,0),ndi.sobel(im,1))
        return np.stack([ndi.map_coordinates(f,(rows+dy,cols+dx),order=1,mode="nearest")
                         for f in parts]).astype("f8")
    x,y=features(a,0.,0.),features(b,match["dy"],match["dx"])
    def cosine(u,v):
        norm=math.sqrt(float(np.sum(u*u)*np.sum(v*v)))
        return float(np.clip(np.sum(u*v)/norm,-1.,1.)) if norm>1.e-8 else 0.
    return cosine(x[0],y[0]),cosine(x[1:],y[1:])


def contacts(labels,radius):
    """Return one neighbouring source near each real four-connected switch.

    Never permit a blend across a hole or another observation. Propagate
    only inside that primary label, in a bounded eight-connected band.
    Conflicting choices at a junction remain single-source.
    """
    h,w=labels.shape
    peer=np.full((h,w),-1,"i2")
    distance=np.full((h,w),radius,"i2")
    junction=np.zeros((h,w),bool)
    for dy,dx in ((-1,0),(1,0),(0,-1),(0,1)):
        other=np.roll(labels,(dy,dx),axis=(0,1))
        if dy:
            other[0 if dy>0 else -1,:]=-1
        else:
            other[:,0 if dx>0 else -1]=-1
        change=(labels>=0)&(other>=0)&(labels!=other)
        junction|=change&(peer>=0)&(other!=peer)
        peer[change]=other[change]
        distance[change]=0
    peer[junction]=-1
    for k in range(1,radius):
        # Level-synchronous propagation ensures no tile order dependence.
        y,x=np.nonzero((distance==k-1)&(peer>=0))
        if not len(x):
            break
        for dy,dx in ((-1,0),(1,0),(0,-1),(0,1),(-1,-1),(-1,1),(1,-1),(1,1)):
            yy,xx=y+dy,x+dx
            ok=(yy>=0)&(yy<h)&(xx>=0)&(xx<w)
            a,b=y[ok],x[ok]
            c,d=yy[ok],xx[ok]
            take=(labels[a,b]==labels[c,d])&(distance[c,d]>=k)
            if dx*dy:
                take&=(labels[a,d]==labels[a,b])|(labels[c,b]==labels[a,b])
            c,d,v=c[take],d[take],peer[a[take],b[take]]
            junction[c,d]|=(peer[c,d]>=0)&(peer[c,d]!=v)
            peer[c,d]=v
            distance[c,d]=k
        peer[junction]=-1
    return peer,distance


def smooth(z):
    v=np.clip(z,0.,1.)
    return v*v*(3.-2*v)


class Review:
    def __init__(self,inputs,block,table="registration.csv"):
        self.images=inputs
        self.grid=inputs[0].grid
        self.block=block
        self.threshold=inputs[0].options["max_shift_px"]
        self.width=min(WIDTH,inputs[0].options["feather_px"])
        self.margin=self.width+2+TAPER
        ids={im.meta["step"]:i for i,im in enumerate(inputs)}
        self.rejected=set()
        with open(table,encoding="utf8",newline="") as src:
            for row in csv.DictReader(src):
                if row["status"]=="risk":
                    a,b=sorted((ids[row["step_a"]],ids[row["step_b"]]))
                    self.rejected.add((int(row["row0"])//block,int(row["column0"])//block,a,b))
        # Bound the cache independently of the number of input scenes. A
        # missing or evicted cell gives the same result on re-evaluation.
        self.measure=lru_cache(maxsize=4096)(self._measure)

    def _measure(self,row,col,a,b):
        # The support is fixed in the original output lattice (not a tile).
        cy,cx=row*CELL+CELL//2,col*CELL+CELL//2
        x,y=cx-RADIUS,cy-RADIUS
        size=2*RADIUS+1
        if x<0 or y<0 or x+size>self.grid["width"] or y+size>self.grid["height"]:
            return None
        inputs=[self.images[i] for i in (a,b)]
        common=np.ones((size,size),bool)
        values=[]
        for im in inputs:
            z,valid,flags,lock=im.read((x,y,size,size))
            common&=valid&~lock&((flags&model.BLOCKED)==0)
            values.append(im.stretch(z))
        cross=inputs[0].meta["sensor"]!=inputs[1].meta["sensor"]
        if not common.all():
            if common.sum()<39**2:
                return None
            # The feature filters extend beyond the search patch. Do not
            # introduce shared artificial edges from the NoData fill value,
            # a manual exclusion, or a neighbouring occlusion. Extension here
            # is exclusively for the filter halo, never the match or output.
            nearest=ndi.distance_transform_edt(~common,return_distances=False,return_indices=True)
            values=[v[tuple(nearest)] for v in values]
        match=model.match(*values,common,cross=cross)
        if not match:
            return None
        # match() checks an inscribed circle. The extremes of its 33 x 33
        # template plus the 6-pixel search are square corners outside it.
        r,c=match["row"],match["column"]
        if not common[r-22:r+23,c-22:c+23].all():
            return None
        shift=math.hypot(match["dx"],match["dy"])
        contrast,gradient=coherence(*values,match)
        code=CODES["passed"]
        if shift>self.threshold:
            code=CODES["displaced"]
        elif contrast<PARAMS["contrast"] or gradient<PARAMS["gradient"]:
            code=CODES["polarity"]
        return code,y+match["row"],x+match["column"],shift,gradient

    def evaluate(self,labels,chips,inner,win,global_grid):
        x,y,w,h=win
        # Include neighbours on the other side of a tile for the taper.
        top,left=(max(0,k.start-TAPER) for k in inner)
        bottom,right=(min(n,k.stop+TAPER) for k,n in zip(inner,labels.shape,strict=True))
        uy,ux=inner[0].start-top,inner[1].start-left
        local=np.s_[top:bottom,left:right]
        l,t=x-ux,y-uy
        reg=global_grid[((np.arange(bottom-top)+t)//self.block)[:,None],
                        ((np.arange(right-left)+l)//self.block)[None,:]]
        data,status,peer,strength=self._evaluate(labels,chips,local,(l,t,right-left,bottom-top),reg)
        core=np.s_[uy:uy+h,ux:ux+w]
        return ({k:(z[core],m[core]) for k,(z,m) in data.items()},status[core],peer[core],strength[core])

    def _evaluate(self,labels,chips,inner,win,registration):
        """Use the actual neighbouring labels, never the best-scoring stranger."""
        x,y,w,h=win
        primary=labels[inner]
        neighbours,distance=contacts(labels,self.width)
        peer=neighbours[inner]
        distance=distance[inner]
        contact=peer>=0
        codes=np.zeros((h,w),"u4")
        shifts=np.full((h,w),np.nan,"f4")
        gradients=shifts.copy()
        strength=np.zeros((h,w),"f4")
        rawspread=np.zeros((h,w),"f4")
        photo=np.zeros((h,w),"f4")
        local=np.zeros((h,w),"f4")
        other=local.copy()
        good=np.zeros_like(contact)
        locked=np.zeros_like(contact)
        guided=self.images[0].options.get("sun_guided")
        if guided:
            light=np.zeros((h,w),"u1")
            second=light.copy()
        for i,(im,m) in enumerate(zip(self.images,chips,strict=True)):
            owner=contact&(primary==i)
            partner=peer==i
            if not (owner.any() or partner.any()):
                continue
            use=owner|partner
            locked[use]|=m["lock"][inner][use]
            if guided:
                light[owner]=m["light"][inner][owner]
                second[partner]=m["light"][inner][partner]
            good[partner]=m["good"][inner][partner]
            # Compare both the pre- and post-enhancement display levels.
            photo[owner]=im.stretch(m["z"][inner][owner])
            rawspread[partner]=im.stretch(m["z"][inner][partner])
            local[owner]=m["tone"][inner][owner]
            other[partner]=m["tone"][inner][partner]
        spread=np.maximum(np.abs(local-other),np.abs(photo-rawspread))
        codes[contact]=CODES["unsupported"]
        codes[contact&good]=CODES["unknown"]
        if guided:
            codes[contact&good&model.incompatible_sun(light,second)]=CODES["illumination"]
        codes[locked]=CODES["manual"]
        rows,cols=np.nonzero(codes==CODES["unknown"])
        if len(rows):
            y0,x0=rows+y,cols+x
            a,b=primary[rows,cols],peer[rows,cols]
            # Include both coarse and local cell keys. Distinct observation
            # pairs in a cell have independent vetoes and local evidence.
            shape=((self.grid["height"]+CELL-1)//CELL,(self.grid["width"]+CELL-1)//CELL,
                   (self.grid["height"]+self.block-1)//self.block,(self.grid["width"]+self.block-1)//self.block,
                   len(chips),len(chips))
            keys=np.ravel_multi_index((y0//CELL,x0//CELL,y0//self.block,x0//self.block,
                                        np.minimum(a,b),np.maximum(a,b)),shape)
            unique,idx=np.unique(keys,return_inverse=True)
            order=idx.argsort()
            start=0
            for key,n in zip(unique,np.bincount(idx),strict=True):
                cy,cx,r,c,i,j=map(int,np.unravel_index(key,shape))
                ids=order[start:start+n]
                start+=n
                yy,xx=rows[ids],cols[ids]
                if (r,c,i,j) in self.rejected:
                    codes[yy,xx]=CODES["prior_risk"]
                    continue
                evidence=self.measure(cy,cx,i,j)
                if not evidence:
                    continue
                reason,v,u,shift,gradient=evidence
                if (v//self.block,u//self.block,i,j) in self.rejected:
                    codes[yy,xx]=CODES["prior_risk"]
                    continue
                reach=np.hypot(y0[ids]-v,x0[ids]-u)
                supported=reach<RANGE
                yy,xx=yy[supported],xx[supported]
                codes[yy,xx]=reason
                shifts[yy,xx]=shift
                gradients[yy,xx]=gradient
                if reason==CODES["passed"]:
                    strength[yy,xx]=smooth((RANGE-reach[supported])/6.)*smooth(1.-distance[yy,xx]/self.width)
        passed=codes==CODES["passed"]
        codes[passed&(spread>=PARAMS["spread"])]=CODES["appearance"]
        strength*=smooth((PARAMS["spread"]-spread)/.12)
        strength[codes!=CODES["passed"]]=0.
        # Blend strictly inward. A missing neighbour, a failed patch or a
        # different pair at a junction cannot receive texture across its edge.
        lo,hi=np.minimum(primary,peer),np.maximum(primary,peer)
        pair=np.where(codes==CODES["passed"],1+lo.astype("i4")*len(chips)+hi,0)
        safe=(pair>0)&(ndi.minimum_filter(pair,3,mode="constant")==ndi.maximum_filter(pair,3,mode="constant"))
        strength*=smooth(ndi.distance_transform_edt(np.pad(safe,1))[1:-1,1:-1]/TAPER)
        tiny=(codes==CODES["passed"])&(strength<1.e-5)
        codes[tiny]=CODES["edge"]
        strength[tiny]=0.
        # Outside the contact band the old overview remains informative.
        # Only the pair-specific pass can authorise a nonzero second weight.
        reg=registration.copy()
        reg[contact]=2
        reg[passed]=1
        reg[(codes==CODES["displaced"])|(codes==CODES["prior_risk"])]=3
        data=dict(partner=(peer.astype("i4")+1,contact),seam_code=(codes,primary>=0),
                  seam_shift=(shifts,np.isfinite(shifts)),seam_gradient=(gradients,np.isfinite(gradients)),
                  all_views=(registration,primary>=0))
        return data,reg,peer,strength


def summarize(layers,grid,inputs):
    from collections import Counter
    reverse={v:k for k,v in CODES.items()}
    counts=Counter()
    released=0
    cross=Counter()
    sensors=np.asarray([""]+[im.meta["sensor"] for im in inputs])
    for y in range(0,grid["height"],256):
        for x in range(0,grid["width"],512):
            win=(x,y,min(512,grid["width"]-x),min(256,grid["height"]-y))
            code=layers["seam_code"].ReadAsArray(*win)
            prior=layers["all_views"].ReadAsArray(*win)
            for k,v in reverse.items():
                counts[v]+=int((code==k).sum())
            use=(code>=1)&(code<=max(reverse))
            a=layers["source"].ReadAsArray(*win)[use]
            b=layers["partner"].ReadAsArray(*win)[use]
            if not np.all((a>=1)&(a<=len(inputs))&(b>=1)&(b<=len(inputs))&(a!=b)):
                raise ValueError("接缝复核的两景来源未正确记录")
            ids=code[use][sensors[a]!=sensors[b]]
            for key,name in reverse.items():
                if key:
                    cross[name]+=int((ids==key).sum())
            released+=int(((code==CODES["passed"])&(prior!=1)).sum())
    return dict(version=VERSION,settings=PARAMS,codes=CODES,pixels=dict(counts),cross=dict(cross),additional=released)

