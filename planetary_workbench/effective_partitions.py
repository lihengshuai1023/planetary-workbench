"""有效区分区计划、按核心范围统计和部分采样断点。"""
import json
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import islice

from . import coverage_grid as cg, partitions
from .domain import ValidationError


def block(window):
    x,y,w,h=window
    return (slice(y,y+h),slice(x,x+w))


def make(region, options):
    opts=partitions.validate(options)
    grid=cg.Grid(region,opts["sample_m"])
    return plan_grid(grid,opts)


def plan_grid(grid, opts):
    # 质量层先做半径 4 的趋势，再做半径 4 的残差统计。
    return partitions.build(grid,opts,minimum_pad=8)


def validate_ids(ids):
    if (not isinstance(ids,list) or len(ids)>partitions.MAX_ACTIVE
            or any(not isinstance(k,str) or not 1<=len(k)<=64 for k in ids)
            or len(set(ids))!=len(ids)):
        raise ValidationError("请重新选择要分析的分块")
    return ids


def target_for(plan,tile_ids):
    import numpy as np
    ids=set(tile_ids)
    tiles=[t for t in plan.tiles if not ids or t["id"] in ids]
    if ids and len(tiles)!=len(ids):
        raise ValidationError("所选分块与当前分区不符，请重新预览")
    grid=plan.grid
    if len(tiles)==len(plan.tiles):
        return tiles,grid.inside
    window=np.zeros((grid.h,grid.w),bool)
    for tile in tiles:
        window[block(tile["window"])]=True
    return tiles,cg.pack(window)&grid.inside


def select_contributors(service, task_id, search_id, body):
    """仅追加勾选。用所选核心的并集匹配本次范围内的有效格，排除未知和外扩区。"""
    from .effective_coverage import active_key,study
    from .effective_overview import _candidates,_samples,scope_args
    if not isinstance(body,dict) or body.keys()-{"scope","ids","options","tile_ids","grid_key"}:
        raise ValidationError("无效的分区勾选参数")
    scope,ids=scope_args(body)
    chosen=validate_ids(body.get("tile_ids"))
    if not chosen:
        raise ValidationError("请先在地图上选择分块")
    searches=service.searches
    _,doc,selected=searches._record(task_id,search_id)
    region=study(doc,service.store.get_task(task_id))
    plan=make(region,body.get("options"))
    if plan.grid.key!=body.get("grid_key") or plan.grid.key!=active_key(searches,task_id,region):
        raise ValidationError("采样网格已变化，请先按新网格完成分析，再勾选贡献影像")
    _,target=target_for(plan,chosen)
    matches=[]
    partial=0
    with searches.connection() as db:
        scenes=_candidates(db,doc,selected,scope,ids)
        for scene,_,bits,checked in _samples(db,task_id,plan.grid,scenes):
            if bits is not None and bits&target:
                matches.append(scenes[scene][1])
                partial+=int(checked is not None)
    result=(searches.mark_pair_scenes(task_id,search_id,matches,True) if matches
            else dict(selected_count=len(selected)))
    return dict(result,matched=len(matches),partial=partial)


def preview(service, task_id, search_id, body):
    """同一全区采样格上，只读现有结果。调整分区不会触发分析或下载。"""
    import numpy as np
    from .effective_coverage import settings,study
    from .effective_overview import _candidates,_samples,scope_args
    if not isinstance(body,dict) or body.keys()-{"options","ids","scope"}:
        raise ValidationError("无效分区预览参数")
    scope,ids=scope_args(body)
    searches=service.searches
    _,doc,selected=searches._record(task_id,search_id)
    region=study(doc,service.store.get_task(task_id))
    saved=settings(searches,task_id,region)
    plan=make(region,body.get("options",saved))
    grid=plan.grid
    # 先全区逐位流式合并。不同分块方案可复用同一采样间距的已查格。
    union=repeat=0
    counts=Counter()
    # 统计有实际有效格的贡献景。不能把已分析但覆盖为零的景计入。
    labels=np.zeros((grid.h,grid.w),dtype=np.uint16)
    hits=np.zeros(len(plan.tiles),dtype=np.int64)
    for i,tile in enumerate(plan.tiles):
        labels[block(tile["window"])]=i
        tile.update(known=0,partial=0)
    partial=Counter()
    def count_checked():
        for checked,num in partial.items():
            cells=np.bincount(labels[grid.expand(checked)],minlength=len(plan.tiles))
            for tile,n in zip(plan.tiles,cells):
                if n:
                    tile["known" if n==tile["cells"] else "partial"]+=num
        partial.clear()
    with searches.connection() as db:
        scenes=_candidates(db,doc,selected,scope,ids)
        for scene,meta,bits,checked in _samples(db,task_id,grid,scenes):
            if bits is not None:
                if meta.get("quality_pending"):
                    counts["quality_pending"]+=1
                elif checked is not None:
                    partial[checked]+=1
                    if len(partial)>=16:
                        count_checked()
                else:
                    counts["known"]+=1
                if bits:
                    hits+=np.bincount(labels[grid.expand(bits)],minlength=len(plan.tiles))>0
                repeat |= union & bits
                union |= bits
            else:
                counts[meta.get("status","unknown")]+=1
    inside=grid.expand(grid.inside)
    valid,both=grid.expand(union),grid.expand(repeat)
    count_checked()
    for tile,n in zip(plan.tiles,hits):
        tile["known"]+=counts["known"]
        tile["partial"]+=counts["quality_pending"]
        tile.update(unknown=counts["unknown"],failed=counts["failed"],hits=int(n),total=len(scenes))
        idx=block(tile["window"])
        count=tile["cells"]
        for name,bits in (("coverage",valid),("overlap",both)):
            tile[name]=100*int((bits[idx]&inside[idx]).sum())/count if tile["known"]+tile["partial"] else None
        tile["pending"]=len(scenes)-sum(tile[k] for k in ("known","failed","unknown","partial"))
    return dict(plan.description(),active=plan.options==partitions.validate(saved),total=len(scenes))


def unpack(blob, size):
    decoder=zlib.decompressobj()
    try:
        value=decoder.decompress(blob or b"",size+1)
    except zlib.error:
        value=None
    if not value or len(value)!=size or not decoder.eof or decoder.unused_data:
        raise ValidationError("分区缓存不完整，请重新分析")
    return value


def restore(searches,task_id,grid,scene):
    """部分结果只保存已读核心中的有效原值。完成后统一计算灰度范围和纹理。"""
    import numpy as np
    with searches.connection() as db:
        row=db.execute("""SELECT metadata,mask,examined,samples FROM effective_masks
                          WHERE task_id=? AND region=? AND scene=?""",(task_id,grid.key,scene)).fetchone()
    if not row or not row["examined"]:
        return None
    try:
        from .effective_coverage import _fresh
        meta=json.loads(row["metadata"])
        if not _fresh(meta):
            return None
        checked=int.from_bytes(unpack(row["examined"],grid.bytes),"little")
        valid=int.from_bytes(unpack(row["mask"],grid.bytes),"little")
        if checked & ~grid.inside or valid & ~checked:
            return None
        values=np.frombuffer(unpack(row["samples"],4*valid.bit_count()),dtype="<f4") if valid else None
        return dict(meta=meta,checked=checked,valid=valid,values=values)
    except (ValidationError,ValueError,TypeError):
        return None


def _bounded_map(fn, tiles, workers):
    if workers==1:
        yield from map(fn,tiles)
        return
    iterator=iter(tiles)
    # 仅发出一批。停止时不在队列中留下整区的待运行任务。
    with ThreadPoolExecutor(max_workers=workers,thread_name_prefix="coverage-block") as pool:
        while batch:=list(islice(iterator,workers)):
            yield from pool.map(fn,batch)


class Session:
    """每个分析线程独立持有。只合并经过核验的相同源、相同层级、相同格网。"""
    def __init__(self,plan,tile_ids,poll,report):
        self.plan=plan
        self.ends=[]
        self.poll=poll
        self.report=report
        self.grid=plan.grid
        self.tiles,self.target=target_for(plan,tile_ids)
        self.previous=None
        self.source=None
        self.total=len(self.tiles)

    def begin(self, previous, force):
        # 强制全区重算还应允许重新选择 COG 层级，避免继承小范围才够用的精细层。
        self.previous=None if force and self.target==self.grid.inside else previous
        self.force=force
        self.source=None
        self.old=None

    def prepare(self, source):
        # 未核实版本时，不拼接不同批次的值。
        self.source=source
        prior=self.previous
        self.old=prior if source and prior and prior["meta"].get("partition_source")==source else None

    def locations(self, transform, geo, full):
        """只投影需要读取的分块。分块共享同一次文件核验和分段读取预算。"""
        import numpy as np
        g=self.grid
        core=g.expand(self.target)
        if self.old and not self.force:
            core &= ~g.expand(self.old["checked"])
        chunks=[]
        self.ends=[]
        offset=0
        hit=False
        for tile in self.tiles:
            self.poll()
            idx=block(tile["window"])
            y,x=np.nonzero(core[idx])
            if not x.size:
                continue
            self.report(tile_id=tile["id"])
            x+=idx[1].start
            y+=idx[0].start
            east,north=transform.transform(g.extent[0]+(x+.5)*g.scale,g.extent[3]-(y+.5)*g.scale)
            cols=(east-geo[0])/geo[1]
            rows=(north-geo[3])/geo[5]
            ok=(cols>=0)&(cols<full["width"])&(rows>=0)&(rows<full["height"])
            if ok.any():
                hit=True
                chunks.append((cols[ok],rows[ok],y[ok]*g.w+x[ok]))
                offset+=int(ok.sum())
            self.ends.append((tile,offset))
        if not hit and not self.old:
            # 选区外的影像可以给当前块贡献零，但全区都未命中时仍应提示核验。
            if self.target==g.inside:
                raise cg.NoStudySamples("投影栅格未命中研究区采样点，请核对位置或减小采样间距")
            for start in range(0,g.n,65536):
                self.poll()
                sl=slice(start,start+65536)
                e,n=transform.transform(g.x[sl],g.y[sl])
                u,v=(e-geo[0])/geo[1],(n-geo[3])/geo[5]
                if ((u>=0)&(v>=0)&(u<full["width"])&(v<full["height"])).any():
                    break
            else:
                raise ValidationError("投影栅格未命中研究区采样点，请核对位置或减小采样间距")
        if not chunks:
            return np.empty(0),np.empty(0),np.empty(0,dtype=np.int64)
        return tuple(np.concatenate(axis) for axis in zip(*chunks))

    def completed_target(self,offset):
        """中止时只登记整块已采完的核心。恰好跨读取批次的块留到下次重读。"""
        import numpy as np
        core=np.zeros((self.grid.h,self.grid.w),bool)
        for tile,stop in self.ends:
            if stop>offset:
                break
            core[block(tile["window"])]=True
        return cg.pack(core)&self.grid.inside

    def checkpoint(self,meta,values,valid,planes,examined):
        g=self.grid
        planes["examined"]=examined
        planes["samples"]=zlib.compress(values[valid].astype("<f4",copy=False).tobytes(),3)
        meta.update(status="partial",partition_source=self.source,examined_cells=examined.bit_count(),
                    examined_percent=g.percent(examined),known_cells=int(valid.sum()),
                    quality_pending=examined==g.inside,
                    reason=("已保存全区采样，继续分析可完成质量检查。" if examined==g.inside else
                            "已分析部分分块。继续分析其余分块后计算研究区有效覆盖率。"))

    def finish(self,meta,values,valid,planes,target=None):
        import numpy as np
        g=self.grid
        examined=self.target if target is None else target
        if target is not None:
            valid &= g.expand(target).ravel()
        old=self.old
        if old:
            if old["meta"]["level"]!=meta["level"]:
                raise ValidationError("预览层级变化。请清除选块，勾选「忽略缓存重新分析」后重算全区")
            # 强制重测在选块中途暂停时，未读完的目标块仍是旧数据，不可标作本轮已查。
            reuse=old["checked"] & (~self.target if self.force else g.inside)
            examined|=reuse
            if old["valid"]:
                at=np.flatnonzero(g.expand(old["valid"]))
                keep=g.expand(reuse).ravel()[at]
                valid[at[keep]]=True
                values[at[keep]]=old["values"][keep]
        if examined!=g.inside or target is not None:
            self.checkpoint(meta,values,valid,planes,examined)
        return examined

    def quality(self,values,valid,planes):
        """所有块使用同一拉伸范围，读含邻域的窗口，只写核心。"""
        import numpy as np
        from .coverage_quality import diagnose
        g=self.grid
        layers={k:np.zeros_like(valid) for k in ("signal","texture","noisy","directional")}
        limits=np.percentile(values[valid],[1,99]) if valid.sum()>=16 else (0,0)
        def compute(tile):
            self.poll()
            target=block(tile["window"])
            if not valid[target].any() or limits[1]<=limits[0]:
                return 0.
            idx=block(tile["read"])
            x,y,w,h=tile["window"]
            dx,dy=x-idx[1].start,y-idx[0].start
            core=block((dx,dy,w,h))
            result={}
            signal,texture,_,scores=diagnose(values[idx],valid[idx],risks=result,limits=limits,return_scores=True)
            result.update(signal=signal,texture=texture)
            for k,a in result.items():
                layers[k][target]=a[core]
            return float(scores[core][texture[core]].sum())
        score=0.
        # 部分续算补齐整景后，需用同一个灰度范围重算跨分区邻域。
        # 进度只计本次所选核心，避免超过本次任务块数。
        states={t["id"]:"running" for t in self.tiles}
        done=0
        for tile,value in zip(self.plan.tiles,_bounded_map(compute,self.plan.tiles,self.plan.workers)):
            self.poll()
            score+=value
            if tile["id"] in states:
                states[tile["id"]]="done"
                done+=1
                if done==self.total or done%max(1,self.total//48)==0:
                    self.report(stage="核对分块质量",tile_id=tile["id"],tiles_done=done,tile_status=states.copy())
        planes.update({k:cg.pack(v) for k,v in layers.items()})
        return round(score/max(1,int(layers["texture"].sum())),6)

