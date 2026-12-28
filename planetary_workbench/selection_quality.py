"""Local evidence on the common equal-area grid. Ranking never changes eligibility."""
from pathlib import Path
import tempfile

from . import coverage_grid as cg
from .domain import ValidationError


FIELDS=("signal","texture","noisy","directional")


class Evidence:
    """Limit extra ranking planes, retaining exact coverage masks in the solver."""
    def __init__(self,grid,count,limit=96*1024**2):
        import numpy as np
        self.grid=grid
        self.positions=None
        if grid.bytes*6*count>limit:
            indices=grid.indices
            if len(indices)!=grid.n:
                indices=indices[grid.expand(grid.inside).ravel()[indices]]
            n=min(len(indices),4096,max(64,limit*8//max(1,6*count)))
            edges=np.linspace(0,len(indices),n+1,dtype=int)
            self.positions=indices[np.random.default_rng(0).integers(edges[:-1],edges[1:])]
        self.data={}

    def sample(self,bits):
        if self.positions is None:
            return bits&self.grid.inside
        import numpy as np
        at=self.positions
        raw=np.frombuffer(bits.to_bytes(self.grid.bytes,"little"),"u1")
        return cg.pack((raw[at//8]>>(at%8))&1)

    def record(self,scene,record):
        self.data[scene]={k:self.sample(record[k]) for k in FIELDS if record.get(k) is not None}

    def add_light(self,scene,known,preferred):
        self.data.setdefault(scene,{}).update(light=self.sample(known),preferred=self.sample(preferred&known))

    def assess(self,entry,bits):
        """Use the intersection for shared strengths, union for possible risks."""
        values=[self.data.get(s,{}) for s in entry.scenes]
        if not bits or not any(values):
            return {}
        sample=self.sample(bits)
        count=sample.bit_count()
        if not count:
            return {}
        detail={"samples":count,"sampled":self.positions is not None}
        def common(name):
            mask=sample
            for item in values:
                if name not in item:
                    return None
                mask &= item[name]
            return mask
        for key in ("signal","texture"):
            mask=common(key)
            if mask is not None:
                detail[key]=mask.bit_count()/count
        if all("noisy" in v and "directional" in v for v in values):
            risk=0
            for item in values:
                risk|=item["noisy"]|item["directional"]
            detail["risk"]=(sample&risk).bit_count()/count
        known=common("light")
        if known:
            detail["light"]=known.bit_count()/count
            detail["preferred"]=common("preferred").bit_count()/count
        # No missing field receives a penalty. No inference from DN or map shade.
        detail["factor"]=(1+.08*detail.get("signal",0)+.18*detail.get("texture",0)
                          -.12*detail.get("risk",0)+.08*detail.get("preferred",0))
        return detail

    def score(self,entry,bits):
        return entry.quality*self.assess(entry,bits).get("factor",1)


def local_lighting(service,evidence,records,eligible,poll):
    """Use only the solar terrain mask paired with the very same local ortho."""
    from .production import document,artifact
    from .stereo_pairs import identity
    base=service.store.data_dir/"production"
    prefix=None
    for scene in eligible:
        meta=records[scene]["meta"]
        if not meta.get("local_path"):
            continue
        path=Path(meta["local_path"])
        if not path.is_relative_to(base) or path.parent.parent.name!="results":
            continue
        poll()
        try:
            if path.resolve()!=path:
                continue
            step=document(path.parent/"step.json")
            solar=(step["result"].get("terrain_support") or {}).get("solar") or {}
            if step["kind"]!="ortho" or solar.get("method")!="solar_section_v1" or not solar.get("positions"):
                continue
            files={f["role"]:f for f in step["files"]}
            product,light=files["product"],files["illumination"]
            if product["attrs"]!=meta["local_attrs"] or artifact(path.parent,product)!=path:
                continue
            layer=artifact(path.parent,light,full=True,poll=poll)
            if prefix is None:
                prefix=service.environment().get("selected_prefix") or ""
            with tempfile.TemporaryDirectory(prefix="pwb-illumination-") as folder:
                directory=Path(folder)
                source=cg._gdal(directory,prefix,path=str(path))
                if (source.get("product")!="ortho" or source.get("run")!=path.parents[2].name
                        or identity(source.get("identity") or "")!=scene):
                    continue
                values=_sample_light(evidence.grid,source,layer,directory,prefix,poll)
            artifact(path.parent,product)
            artifact(path.parent,light)
            if values is not None:
                sun,shadow=values
                evidence.add_light(scene,sun|shadow,shadow if scene.endswith("S") else sun)
        except (OSError,ValueError,KeyError,TypeError,ValidationError):
            # Missing optional metadata is recoverable, cancellation isn't.
            poll()
            continue


def _sample_light(grid,source,path,directory,prefix,poll):
    import numpy as np
    from pyproj import Transformer
    info=cg._gdal(directory,prefix,path=str(path))
    level=info["levels"][0]
    geo=info.get("transform")
    if (info["product"]!="illumination" or info["run"]!=source["run"] or not info["proj"]
            or not geo or geo[2] or geo[4] or geo[1]<=0 or geo[5]>=0 or
            any(source[k]!=info[k] for k in ("proj","transform")) or
            any(source["levels"][0][k]!=level[k] for k in ("width","height"))):
        return None
    x,y=Transformer.from_crs(grid.proj,info["proj"],always_xy=True).transform(grid.x,grid.y)
    x,y=np.floor((x-geo[0])/geo[1]),np.floor((y-geo[3])/geo[5])
    valid=(x>=0)&(x<level["width"])&(y>=0)&(y<level["height"])
    points=np.asarray([x[valid],y[valid]],dtype=np.int64)
    cols,rows=level["block"]
    if len(np.unique(points[0]//cols+(points[1]//rows)*((level["width"]+cols-1)//cols)))>6000:
        return None
    at=grid.indices[valid]
    codes=np.zeros(grid.w*grid.h,dtype="u1")
    for first in range(0,len(at),cg.READ_LIMIT):
        poll()
        sl=slice(first,first+cg.READ_LIMIT)
        np.save(directory/"indices.npy",points[:,sl],allow_pickle=False)
        cg._gdal(directory,prefix,path=str(path),level=0,remote=False,zero_null=False)
        with np.load(directory/"pixels.npz",allow_pickle=False) as data:
            values=data["values"]
            ok=data["valid"] & np.isin(values,(1,2))
            codes[at[sl][ok]]=values[ok]
    return cg.pack(codes==1),cg.pack(codes==2)
