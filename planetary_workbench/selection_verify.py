"""用已有目录信息安排小批核验。稀疏抽样只决定先后，不作为成图证据。"""
import math
from struct import Struct

from . import coverage_grid as cg

MAX_BATCH = 12


class PairGeometry:
    """只保留最近一组几何关系。每次用当前影像的数据重新判定成像、遮挡、预算和精度。"""

    edge = Struct("<IIddd")
    maximum = 16 * 1024 * 1024

    def __init__(self):
        self.key = None
        self.edges = bytearray()

    def evaluate(self, service, tid, data, region, items, include, records, progress, visit, uncertain, forecast, *, subset=None):
        from . import stereo_pairs as sp
        from .auditstate import fingerprint
        limits = sp._filters(data, region)
        minimum = limits.pop("min_effective", None)
        key = fingerprint((tid, data["search_id"], region, subset.area.wkb_hex if subset else None, limits, [fingerprint(v) for v in items.values()]))
        entries = list(items.values())
        # Cache the reason for a geometry exclusion only. Re-evaluate effective coverage from current masks.
        effective_exclusion = None

        def check(a, b, score, angle, ratio):
            nonlocal effective_exclusion
            x, y = a["scene"], b["scene"]
            if score >= 0 and forecast and forecast.pair(x,y,score,angle,ratio):
                return
            if minimum is not None:
                left, right = records.get(x,{}), records.get(y,{})
                coverage = None
                if left.get("mask") is not None and right.get("mask") is not None:
                    coverage = 100*(left["mask"] & right["mask"]).bit_count()/left["meta"]["grid_cells"]
                if coverage is None or coverage < minimum:
                    if len(include)==2:
                        effective_exclusion = dict(key="min_effective", value=coverage)
                    return
            if score < 0:
                uncertain(a,b)
            else:
                visit(a,b,score,angle,ratio)

        if self.key == key and include <= self.included:
            progress(stage="复用像对几何，按最新有效区复核")
            for n,(i,j,score,angle,ratio) in enumerate(self.edge.iter_unpack(self.edges)):
                if n % 512 == 0:
                    progress()
                a,b = entries[i],entries[j]
                if a["scene"] in include and b["scene"] in include:
                    check(a,b,score,angle,ratio)
            return True, effective_exclusion or (self.exclusion if include==self.included else None)

        self.key = None
        self.edges.clear()
        positions = {scene:i for i,scene in enumerate(items)}
        complete = True
        def collect(a,b,score=-1.,angle=0.,ratio=0.):
            nonlocal complete
            if complete:
                if len(self.edges)+self.edge.size > self.maximum:
                    # 缓存到顶时继续计算全部候选，不保存半份结果。
                    self.edges.clear()
                    complete = False
                else:
                    self.edges.extend(self.edge.pack(positions[a["scene"]],positions[b["scene"]],score,angle,ratio))
            check(a,b,score,angle,ratio)

        review = sp.evaluate(service,tid,dict(data,filters=limits),progress,visitor=collect,include=include,
                             masks={},uncertain=collect,prepared=entries,subset=subset)
        exclusion = review.get("exclusion") if len(include)==2 else None
        if complete:
            self.included = frozenset(include)
            self.exclusion = exclusion
            self.key = key
        return False, effective_exclusion or exclusion


class Forecast:
    def __init__(self, grid, rows, unknown, masks, existing, metadata, opts, excluded, progress, projected, sizes):
        import numpy as np
        import shapely as sh

        self.grid = grid
        self.rows = rows
        self.unknown = unknown
        self.existing = existing
        self.excluded = excluded
        self.sizes = sizes
        self.budget = opts.get("budget")
        self.anchors = set(opts.get("anchors",[]))
        self.over_budget = set()
        self.best = {}
        self.repeat=opts.get("repeat",1)
        self.independent=self.repeat>1 and opts.get("repeat_basis")=="disjoint" and opts["mode"]!="single"
        self.progress=progress
        self.retry = set()
        self.outside = self.unlocated = 0
        self.samples = {}
        self.pending = set()
        # 在等面积采样序列内分层取样，避免固定步长只落在栅格的少数几列。
        n = grid.n
        cuts = np.linspace(0,n,min(n,1024)+1,dtype=int)
        take = np.random.default_rng(0).integers(cuts[:-1],cuts[1:])
        if n!=len(grid.indices):
            # 局部补测只改了 inside，坐标序列仍对应全研究区。
            active = grid.expand(grid.inside).ravel()[grid.indices]
            take = np.flatnonzero(active)[take]
        self.pixels = grid.indices[take]
        self.masks = masks
        self.locked = {s for key in opts.get("locked",[]) for s in key.split("+")}
        x,y = grid.x[take], grid.y[take]
        for i,s in enumerate(sorted(unknown)):
            if i%64==0:
                progress(stage="用已有足迹初筛核验范围")
            row = rows[s]
            relation = row.get("region_relation") or {}
            if relation.get("status") in ("disjoint","touches") or (
                    opts.get("min_coverage") is not None and relation.get("coverage_percent") is not None
                    and relation["coverage_percent"] < opts["min_coverage"]):
                self.outside += 1
                continue
            poly = projected.get(s)
            if poly is None:
                self.unlocated += 1
                continue
            try:
                if poly.disjoint(grid.area):
                    self.outside += 1
                    continue
                self.samples[s] = cg.pack(sh.intersects_xy(poly,x,y))
            except (ValueError,TypeError,sh.errors.GEOSException):
                self.unlocated += 1
                continue
            meta = metadata[s]
            if (meta.get("status") in ("failed","unknown") and meta.get("source")!="本地复核"
                    or opts["mask"] in meta.get("missing_planes",[])
                    or opts.get("min_scene_rate") is not None and meta.get("scene_rate") is None
                    and meta.get("scene_rate_info",{}).get("reason")):
                self.retry.add(s)
            self.pending.add(s)
            if opts["mode"]=="single":
                self.consider((s,), 1.)

    def sample(self, bits):
        import numpy as np
        raw = np.frombuffer(bits.to_bytes(self.grid.bytes,"little"),"u1")
        return cg.pack((raw[self.pixels//8] >> (self.pixels%8)) & 1)

    def pair(self, a, b, score, angle, ratio):
        if a not in self.unknown and b not in self.unknown:
            return False
        if (0 < angle < 90 and math.isfinite(ratio) and math.isfinite(score)
                and a+"+"+b not in self.excluded and b+"+"+a not in self.excluded):
            self.consider((a,b), .5+score/100)
        return True

    def consider(self, scenes, quality):
        missing = tuple(s for s in scenes if s in self.pending)
        if not missing:
            return
        # 核验前只排除单独入选就一定超预算的组合。其他组合的共景费用由求解器去重。
        if self.budget is not None:
            required = self.anchors.union(scenes) - self.existing
            if sum(self.sizes[s] or math.inf for s in required)>self.budget:
                self.over_budget.update(missing)
                return
        bits = -1
        for s in scenes:
            if s not in self.samples:
                self.samples[s] = self.sample(self.masks[s])
            bits &= self.samples[s]
        # 保留窄条带。稀疏采样没命中不等于两景无交集。
        scale = max(self.rows[s].get("resolution_m") or 10 for s in scenes)
        quality *= (.75+.25/max(1,scale)) * (1+.25*sum(s in self.existing for s in scenes))
        priority = (not self.retry.intersection(missing), bool(self.locked.intersection(scenes)),
                    (bits.bit_count()+1)*quality/len(missing),scenes)
        for s in missing:
            # Keep the strongest partner and geographically complementary
            # alternatives without retaining the quadratic pair list.
            options=self.best.setdefault(s,[])
            if len(options)==6 and priority<=options[-1][0] and not bits&~options[0][2]:
                # This lower-ranked edge adds no cells beyond the protected
                # first edge. It would be the one discarded below.
                continue
            options.append((priority,missing,bits,quality))
            options.sort(reverse=True)
            if len(options)>6:
                seen=shared=0
                for _,_,area,_ in options:
                    shared|=area&seen
                    seen|=area
                def retention(i):
                    rank,_,area,_=options[i]
                    # Preserve fresh and locked candidates before ranking
                    # unique sampled area. Equal gains retain the old order.
                    return (*rank[:2],(area&~shared).bit_count(),rank[2:])
                del options[min(range(1,len(options)),key=retention)]

    def batch(self, covered, *, refine=False, chosen=()):
        """核验队列复用最终求解的计数规则，目录足迹不进入实测覆盖结果。"""
        from .selection_solver import Candidate,additional,increment
        from .selection_matching import Matching
        # 不用上次失败的景填满新的一批。涉及失败景的组合留给显式重试。
        all_options={v for entries in self.best.values() for v in entries}
        fresh = {v for v in all_options if v[0][0]}
        options = fresh or all_options
        planned = []
        ends = []
        matching=Matching(self.repeat,self.progress) if self.independent else None
        layers=matching.layers if matching else [0]*self.repeat
        previous={}
        def add(scenes,bits,commit):
            entry=Candidate(scenes,1,qualified=bits)
            if matching:
                return matching.add(entry,self.samples,commit=commit)
            gain=additional(entry,bits,previous,commit=commit)&~layers[-1]
            if commit:
                increment(layers,gain)
            return gain
        if not options:
            return dict(ids=[],ends=[],retry_only=False)
        if self.repeat>1:
            for entry in chosen:
                for s in entry.scenes:
                    if s not in self.samples:
                        self.samples[s]=self.sample(self.masks[s])
                add(entry.scenes,self.sample(entry.bits(self.masks)),True)
        else:
            layers[0]=self.sample(covered)
        while len(planned)<MAX_BATCH:
            self.progress()
            def rank(indexed):
                i,item=indexed
                if i and not i%512:
                    self.progress()
                priority,missing,bits,quality = item
                cost = len(set(missing).difference(planned))
                if self.repeat>1:
                    delta=add(priority[3],bits,False)
                    gain=delta.bit_count()+.5*(delta&layers[-2]).bit_count()
                else:
                    gain=(bits&~layers[0]).bit_count()
                if refine:
                    # 达标后也给已覆盖区域的替代片机会。目录数据仅用于排序。
                    gain += .5*bits.bit_count()
                return (*priority[:2], (gain+1)*quality/cost, *priority[2:])
            choices = (v for v in options if 0<len(set(v[1]).difference(planned))<=MAX_BATCH-len(planned))
            best = max(enumerate(choices),key=rank,default=None)
            if best is None:
                break
            priority,missing,bits,_ = best[1]
            planned.extend(s for s in missing if s not in planned)
            ends.append(len(planned))
            add(priority[3],bits,True)
        return dict(ids=[self.rows[s]["id"] for s in planned], ends=ends,
                    retry_only=bool(planned and not fresh))
