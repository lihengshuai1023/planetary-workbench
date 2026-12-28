"""单景/同源像对的多重集合覆盖。以不同观测的新增成本计价，共用一景不重复收费。"""
from dataclasses import dataclass
import math
from .domain import ValidationError


@dataclass(slots=True, frozen=True)
class Candidate:
    scenes: tuple
    quality: float
    angle: float | None = None
    ratio: float | None = None
    qualified: int | None = None
    sigma_m: float | None = None
    visibility: str | None = None

    @property
    def key(self):
        return "+".join(self.scenes)

    def bits(self, masks):
        bits=masks[self.scenes[0]]
        shared=bits if len(self.scenes)==1 else bits & masks[self.scenes[1]]
        return shared if self.qualified is None else shared & self.qualified


def increment(layers, bits):
    # 第 i 位面表示累计至少 i+1 次。倒序更新，防止单个像对重复计数。
    for i in range(len(layers)-1,0,-1):
        layers[i] |= layers[i-1] & bits
    layers[0] |= bits


def exposure(scene):
    if scene.startswith("M") and scene[-1:] in ("L","R") and scene[1:-1].isdigit():
        return scene[:-1]
    return scene


def observation(candidate):
    # NAC 同一曝光的左右条带可补宽，同一对曝光重复覆盖的位置只计一对。
    family=tuple(sorted(exposure(s) for s in candidate.scenes))
    return family if family!=tuple(sorted(candidate.scenes)) else None


def additional(candidate, bits, earlier, *, commit=False):
    key = observation(candidate)
    if key is None:
        return bits
    previous = earlier.get(key, 0)
    if commit:
        earlier[key] = previous | bits
    return bits & ~previous


def planes(candidates, masks):
    earlier = {}
    for candidate in candidates:
        yield additional(candidate, candidate.bits(masks), earlier, commit=True)


def union(candidates, masks, repeat, *, disjoint=False, poll=lambda:None):
    if disjoint and repeat>1:
        from .selection_matching import Matching
        return Matching.build(candidates,masks,repeat,poll).layers
    layers=[0]*repeat
    for bits in planes(candidates,masks):
        increment(layers,bits)
    return layers


def _preference(strategy, entry, value, gain, additions, downloads, sizes, local, pixels, acquired, ties,quality=None):
    quality=entry.quality if quality is None else quality
    cost = downloads if strategy == "local" else len(additions)
    if strategy == "volume":
        amounts = [sizes.get(s) for s in additions if s not in local]
        if any(v is None for v in amounts):
            return (0, value)
        return (2 if not amounts else 1, value / max(1,sum(amounts)),quality)
    if strategy == "compute":
        # 预处理同一景只计一次，密集匹配按实际像对计两幅输入。
        work = [pixels.get(s) for s in additions]
        if len(entry.scenes) == 2:
            work.extend(pixels.get(s) for s in entry.scenes)
        if any(v is None for v in work):
            return (0,value)
        return (1,value / max(1,sum(work)),entry.quality,-downloads)
    if strategy == "quality":
        weight = max(1,quality)
        if entry.sigma_m is not None:
            weight /= max(.01,entry.sigma_m)
        return (weight * value, gain, -downloads)
    if strategy == "stability":
        # 共享同一景的观测误差有关联。实测连接有利于入网，不代表高程达标。
        shared = sum(s in acquired for s in entry.scenes)
        support = sum(min(2,ties.get(s,0)) for s in entry.scenes)
        merit = (1+.08*support) * (1+max(0,quality)/100) / (1+.5*shared)
        return (value * merit, gain,-downloads)
    return (cost==0, value/max(cost,1), gain, -len(additions), -downloads, quality)


def _repair_set(entries,masks,local,prepaid,required,repeat,strategy,sizes,budget,population,poll):
    """Exhaustively compare small repair sets, counting shared inputs once.

    Keep coverage defined on the equal-area grid. Original target counts
    resolve ties without promoting an isolated unmapped pixel to success.
    """
    entries=sorted(entries,key=lambda e:e.key)
    regions=[e.bits(masks) for e in entries]
    best=None
    selected=()
    checked=0
    def visit(i,picked,used,spent,levels,families):
        nonlocal best,selected,checked
        if i==len(entries):
            checked+=1
            if not checked%128:
                poll()
            area=levels[-1].bit_count()
            success=area>=required
            expense=(-len(used-local),-len(used))
            if strategy=="fewest":
                expense=expense[::-1]
            # A tight budget may leave no cell at the required multiplicity.
            # Preserve partial observational support without declaring success.
            partial=sum(layer.bit_count() for layer in levels[:-1]) if not area else 0
            rank=(success,0 if success else area,partial,*expense,area,population(levels[-1]),
                  -len(picked),sum(e.quality for e in picked))
            if best is None or rank>best:
                best,selected=rank,picked
            return
        visit(i+1,picked,used,spent,levels,families)
        entry=entries[i]
        need=set(entry.scenes)-prepaid-used
        if budget is not None:
            spent+=sum(sizes.get(s) or math.inf for s in need-local)
            if spent>budget:
                return
        updated=levels.copy()
        seen=families.copy()
        increment(updated,additional(entry,regions[i],seen,commit=True))
        visit(i+1,(*picked,entry),used|need,spent,updated,seen)
    visit(0,(),set(),0,[0]*repeat,{})
    ordered=sorted(selected,key=lambda e:(len(set(e.scenes)-local-prepaid),-population(e.bits(masks)),-e.quality))
    return ordered,checked


def required_cells(count, target):
    """手动组合和自动选片都按未取整的目标判断覆盖格数。"""
    if type(target) not in (int, float) or not 0 < target <= 100:
        raise ValidationError("目标覆盖率应大于 0 且不超过 100%")
    return math.ceil(count * target / 100 - 1e-10)


def solve(candidates, masks, local, region, target=100, repeat=1, *, prefer_local=False,
          locked=(), poll=lambda:None, budget=None, sizes=None, prepaid=(), gap_ok=None, strategy=None, pixels=None, ties=None,
          repair_population=None,disjoint=False,ranking=None,refine_network=None):
    """先按增量/成本选取，再移除冗余。不给启发式结果作最优性承诺。"""
    if type(repeat) is not int or not 1<=repeat<=8:
        raise ValidationError("最低覆盖次数为 1–8")
    if strategy is None:
        strategy = "local" if prefer_local else "fewest"
    if strategy not in ("local","fewest","volume","compute","quality","stability"):
        raise ValidationError("请选择可用的推荐策略")
    pixels, ties = pixels or {}, ties or {}
    n=region.bit_count()
    if not n:
        raise ValidationError("研究区没有采样点")
    required=required_cells(n, target)
    local=set(local)
    masks={s:bits & region for s,bits in masks.items()}
    available={}
    all_layers=[0]*repeat
    local_layers=[0]*repeat
    strict=disjoint and repeat>1
    if strict:
        from .selection_matching import Matching
        all_pairs=Matching(repeat,poll)
        local_pairs=Matching(repeat,poll)
        picked_pairs=Matching(repeat,poll)
    def evaluate(entries):
        return union(entries,masks,repeat,disjoint=strict,poll=poll)
    seen={}
    # 只有 NAC 同次曝光的左右条带可能形成同一观测对。按最多四种条带组合
    # 查找已有候选，避免为每一种曝光组合长期保存一幅全区位掩膜。
    from itertools import product
    families={}
    for scene in masks:
        families.setdefault(exposure(scene),[]).append(scene)
    siblings={s:v for v in families.values() if len(v)>1 for s in v}
    for idx,entry in enumerate(candidates):
        if idx%1024==0:
            poll()
        if len(entry.scenes) not in (1,2) or any(k not in masks for k in entry.scenes):
            continue
        if len({exposure(s) for s in entry.scenes})!=len(entry.scenes):
            continue
        key=tuple(sorted(entry.scenes))
        if key in available:
            continue
        bits=entry.bits(masks)
        if bits:
            here=all(s in local for s in key)
            fresh=local_bits=bits
            if repeat>1 and any(s in siblings for s in key):
                for peer in product(*(siblings.get(s,(s,)) for s in key)):
                    other=available.get(tuple(sorted(peer)))
                    if other:
                        overlap=other.bits(masks)
                        fresh&=~overlap
                        if here and all(s in local for s in peer):
                            local_bits&=~overlap
            available[key]=entry
            if strict:
                all_pairs.add(entry,masks)
                if here:
                    local_pairs.add(entry,masks)
            else:
                increment(all_layers,fresh)
                if here:
                    increment(local_layers,local_bits)
    if strict:
        all_layers=all_pairs.layers
        local_layers=local_pairs.layers
        del all_pairs,local_pairs
    reachable=all_layers[-1]
    need=min(required,reachable.bit_count())
    # 不可达时，尽量覆盖全部可达部分。第二目标为如实显示其余位置的覆盖次数。
    goal=reachable
    chosen=[]
    acquired=set()
    prepaid=set(prepaid)
    layers=picked_pairs.layers if strict else [0]*repeat
    forced=set()
    sizes=sizes or {}
    spent=0
    def cost_of(entry):
        return sum(sizes.get(s) or math.inf for s in entry.scenes if s not in local and s not in acquired and s not in prepaid)
    def take(entry, force=False):
        nonlocal spent
        if budget is not None:
            spent+=cost_of(entry)
            if spent>budget:
                raise ValidationError("锁定景的预计下载量超出预算或大小未知，请核对大小或调整预算")
        chosen.append(entry)
        acquired.update(entry.scenes)
        if strict:
            picked_pairs.add(entry,masks)
        else:
            increment(layers,additional(entry,entry.bits(masks),seen,commit=True))
        del available[tuple(sorted(entry.scenes))]
        if force:
            forced.add(entry.key)

    for s in sorted(set(locked),key=lambda k:("+" not in k,k)):
        pair=tuple(sorted(s.split("+")))
        if len(pair)==1 and s in acquired:
            continue
        if len(pair)==2 and any(tuple(sorted(v.scenes))==pair for v in chosen):
            continue
        choices=[e for key,e in available.items() if (len(pair)==2 and key==pair) or (len(pair)==1 and s in key)]
        if not choices:
            raise ValidationError("锁定项 "+s+" 没有通过当前分析与筛选，请解除锁定或调整条件")
        within=[e for e in choices if budget is None or spent+cost_of(e)<=budget]
        take(max(within or choices,key=lambda e:((e.bits(masks)&~layers[-1]).bit_count(),
                                               -sum(s not in local for s in e.scenes),e.quality)),True)
    enumerated=0
    # Bound both subset count and bit-plane traffic. A connected-gap
    # constraint still uses the existing topology-aware reduction below.
    if (not strict and repair_population is not None and strategy in ("local","fewest") and not locked and not gap_ok
            and need and 0<len(available)<=12 and
            (1<<len(available))*((region.bit_length()+7)//8)*(repeat+len(repair_population.planes))<=256*1024**2):
        picked,enumerated=_repair_set(available.values(),masks,local,prepaid,required,repeat,strategy,
                                      sizes,budget,repair_population,poll)
        for entry in picked:
            take(entry)
    # 仅在覆盖率已满足时计算连通性。目标无法实现时仍尽量填到可达上限。
    while not enumerated and (layers[-1].bit_count()<need or (gap_ok and not gap_ok(layers[-1]))):
        poll()
        best=None
        missing=goal & ~layers[-1]
        peak=None
        for i,entry in enumerate(available.values()):
            if i % 4096==0:
                poll()
            bits=additional(entry,entry.bits(masks),seen) & missing
            if strict and bits:
                # Edges with no immediate increase are considered last:
                # AC then BD can replace AB via an augmenting path.
                progress=picked_pairs.add(entry,masks,commit=False)&missing
                bits=progress or bits
            gain=bits.bit_count()
            if not gain or budget is not None and spent+cost_of(entry)>budget:
                continue
            # 先复用已引入的影像。立体的第二景已在另一对使用时只需计一份成本。
            additions=[s for s in entry.scenes if s not in acquired and s not in prepaid]
            downloads=sum(s not in local for s in additions)
            complete=(bits & layers[-2]).bit_count() if repeat>1 else gain
            rank=_preference(strategy,entry,gain+complete*.08,complete,additions,downloads,
                             sizes,local,pixels,acquired,ties,ranking.score(entry,bits) if ranking else None)
            if repair_population is not None and strategy in ("local","fewest"):
                rank=(*rank[:-1],repair_population(bits),rank[-1])
            if strict:
                rank=(bool(progress),*rank)
            if peak is None or rank>peak:
                peak,best=rank,entry
        if best is None:
            break
        take(best)
    # 不能满足重复次数时仍列出低于门槛位置的最佳部分覆盖，避免把一次覆盖说成零次。
    if not need and repeat>1 and available and not chosen:
        smaller=solve(available.values(), masks, local, region, target, repeat-1,
                      prefer_local=prefer_local,poll=poll,budget=budget,sizes=sizes,prepaid=prepaid,gap_ok=gap_ok,
                      strategy=strategy,pixels=pixels,ties=ties,repair_population=repair_population,disjoint=disjoint,ranking=ranking)
        for item in smaller["chosen"]:
            take(item)
    exchange=None
    from .selection_exchange import LARGE_PLAN_LIMIT
    if not enumerated and available and (budget is not None or strict or len(chosen)>LARGE_PLAN_LIMIT):
        from .selection_exchange import improve,costs
        original_keys={e.key for e in chosen}
        def assess_trial(entries):
            # Score only new support at each step, in the order ultimately
            # reported to the user. Whole-scene quality here can undo the
            # gap-aware choices above, especially with a locked first image.
            if not ranking and strategy!="quality":
                return evaluate(entries),sum(e.quality for e in entries)/len(entries)
            matcher=Matching(repeat,poll) if strict else None
            trial=matcher.layers if strict else [0]*repeat
            earlier={}
            score=0.
            samples=0
            for idx,e in enumerate(entries):
                if idx and not idx%128:
                    poll()
                if strict:
                    added=matcher.add(e,masks)
                else:
                    fresh=additional(e,e.bits(masks),earlier,commit=True)
                    added=fresh&~trial[-1]
                    increment(trial,fresh)
                if added:
                    weight=ranking.score(e,added) if ranking else e.quality
                    if strategy=="quality" and e.sigma_m is not None:
                        weight/=max(.01,e.sigma_m)
                    count=added.bit_count()
                    score+=count*weight
                    samples+=count
            return trial,score/max(1,samples)
        chosen,exchange=improve(chosen,available.values(),forced,local,prepaid,budget,sizes,strategy,
                                required,gap_ok,assess_trial,poll,strict,repair_population)
    # 逐像元核对去掉一个组合后的达标覆盖，优先尝试消去带来更多下载的弱项。
    peers = {}
    for e in chosen:
        key = observation(e)
        if key:
            peers.setdefault(key,[]).append(e)
    removed=set()
    def unique(entry):
        bits = entry.bits(masks)
        for other in peers.get(observation(entry),()):
            if other is not entry and other.key not in removed:
                bits &= ~other.bits(masks)
        return bits

    if strict:
        del picked_pairs
        # Removing an edge may permit another maximum matching. A plain
        # edge count cannot establish which cells actually lose support.
        achieved=evaluate(chosen)
        for e in sorted(chosen,key=lambda e:(sum(s in local for s in e.scenes),e.quality)):
            poll()
            if e.key in forced:
                continue
            trial=[other for other in chosen if other is not e]
            rest=evaluate(trial)
            if (rest[-1]==achieved[-1] and (achieved[-1] or rest==achieved)
                    or need and rest[-1].bit_count()>=need and (gap_ok is None or gap_ok(rest[-1]))):
                achieved=rest
                chosen=trial
        picked_pairs=Matching(repeat,poll)
        def lost_without(group):
            return 100*(achieved[-1]&~evaluate(e for e in chosen if e not in group)[-1]).bit_count()/n
    elif need:
        counts={}
        for entry in chosen:
            for s in entry.scenes:
                counts[s]=counts.get(s,0)+1
        order=sorted(chosen,key=lambda v: (sum((s not in local or not prefer_local) and counts[s]==1
                                                for s in v.scenes),-v.quality),reverse=True)
        # 逐像元计数只在选定的集合内展开，避免对成千上万候选缓存稠密数组。
        import numpy as np
        size=(region.bit_length()+7)//8
        def plane(bits):
            return np.unpackbits(np.frombuffer(bits.to_bytes(size,"little"),"u1"),bitorder="little")
        count=np.zeros(size*8,np.int32)
        for bits in planes(chosen,masks):
            count+=plane(bits)
        actual=int(np.count_nonzero(count>=repeat))
        for e in order:
            poll()
            if e.key in forced:
                continue
            hit=plane(unique(e))
            lost=int(np.count_nonzero((count==repeat) & hit))
            if actual-lost>=need:
                if gap_ok and lost:
                    remaining=np.packbits(count-hit>=repeat,bitorder="little").tobytes()
                    if not gap_ok(int.from_bytes(remaining,"little")):
                        continue
                actual-=lost
                count-=hit
                removed.add(e.key)
        chosen=[e for e in chosen if e.key not in removed]
    if refine_network and chosen:
        # Keep a single final accounting path. Rebuilding the exposure groups
        # is essential when only one strip of a NAC exposure has changed.
        revised=refine_network(chosen,forced,evaluate)
        if revised!=chosen:
            chosen=revised
            if strict:
                achieved=evaluate(chosen)
            elif need:
                removed.clear()
                peers.clear()
                count.fill(0)
                for e in chosen:
                    if key:=observation(e):
                        peers.setdefault(key,[]).append(e)
                for bits in planes(chosen,masks):
                    count+=plane(bits)
    seen={}
    layers=picked_pairs.layers if strict else [0]*repeat
    gains=[]
    support={}
    # 独立贡献按最终组合中删除该景（连同所有引用它的像对）损失的达标面积计算。
    # 逐对新增贡献与选择顺序有关，不能拿来代替独立贡献。
    memberships={}
    for entry in chosen:
        for s in entry.scenes:
            memberships.setdefault(s,[]).append(entry)
    for s,group in memberships.items():
        poll()
        if not need:
            support[s]=0
        elif strict:
            support[s]=lost_without(group)
        elif len(group)==1:
            support[s]=100*int(np.count_nonzero((count==repeat)&plane(unique(group[0]))))/n
        else:
            without=count.copy()
            # 一景可能参与同一对曝光的多个左右条带，不能从总次数中减去多遍。
            deducted=set()
            for item in group:
                family=observation(item)
                if not family:
                    without-=plane(item.bits(masks))
                elif family not in deducted:
                    lost=kept=0
                    for peer in peers[family]:
                        if peer.key in removed:
                            continue
                        if s in peer.scenes:
                            lost|=peer.bits(masks)
                        else:
                            kept|=peer.bits(masks)
                    without-=plane(lost & ~kept)
                    deducted.add(family)
            support[s]=100*int(np.count_nonzero((count>=repeat)&(without<repeat)))/n
    from collections import Counter
    uses=Counter(exposure(s) for entry in chosen for s in entry.scenes)
    for entry in chosen:
        bits=entry.bits(masks)
        prior=layers[-1]
        before=prior.bit_count()
        new=picked_pairs.add(entry,masks) if strict else additional(entry,bits,seen,commit=True)
        contributed=(new & ~layers[-1]).bit_count()
        if strict:
            contributed=(new & ~prior).bit_count()
            exclusive=support[entry.scenes[0]] if len(memberships[entry.scenes[0]])==1 else lost_without([entry])
        else:
            increment(layers,new)
            exclusive=100*int(np.count_nonzero((count==repeat)&plane(unique(entry))))/n if need else 0
        gains.append(dict(key=entry.key,scenes=list(entry.scenes),quality=round(entry.quality,2),
                          shared=[s for s in entry.scenes if uses[exposure(s)]>1],
                          angle=entry.angle,ratio=entry.ratio,sigma_m=entry.sigma_m,visibility=entry.visibility,coverage=100*bits.bit_count()/n,
                          gain=100*(layers[-1].bit_count()-before)/n,
                          exclusive=exclusive,
                          additional=100*contributed/n,locked=entry.key in forced))
        if ranking:
            added=new&~prior
            detail=ranking.assess(entry,added or bits)
            if "factor" in detail:
                gains[-1].update(local_quality=dict(detail,new_area=bool(added)),
                                 quality=round(entry.quality*detail["factor"],2))
        if repair_population is not None:
            gains[-1].update(target_pixels=repair_population(bits),
                             gain_pixels=repair_population(layers[-1]&~prior))
    if exchange and exchange["rounds"]:
        # Include the final redundancy removal in the comparison shown to users.
        final={e.key for e in chosen}
        _,d,u,b=costs(chosen,prepaid,local,sizes)
        exchange.update(removed=sorted(original_keys-final),added=sorted(final-original_keys),
                        after=layers[-1].bit_count())
        exchange["downloads"][1],exchange["unknown"][1],exchange["bytes"][1]=d,u,b
    return dict(chosen=chosen,scenes=list(dict.fromkeys(s for v in chosen for s in v.scenes)),
                contributions=gains, layers=layers,existing=local_layers[-1],reachable=reachable,
                selected_local=evaluate([v for v in chosen if all(s in local for s in v.scenes)])[-1],
                exclusive=support,enumerated=enumerated,disjoint=disjoint,exchange=exchange,
                satisfied=layers[-1].bit_count()>=required and (gap_ok is None or gap_ok(layers[-1])), required=required)
