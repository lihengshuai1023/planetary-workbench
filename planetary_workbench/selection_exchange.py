"""Bounded local exchanges on the selected portfolio, charging shared inputs once."""
from itertools import combinations, chain
from heapq import nsmallest
from collections import Counter

LARGE_PLAN_LIMIT=64
EXCHANGE_BYTES=128*1024**2


def costs(rows,prepaid,local,sizes):
    scenes={s for e in rows for s in e.scenes}-prepaid
    downloads=scenes-local
    known=[sizes.get(s) for s in downloads]
    return (len(scenes),len(downloads),sum(not v for v in known),sum(v or 0 for v in known))


def improve(chosen, pool, forced, local, prepaid, budget, sizes, strategy, required,
            gap_ok, assess_trial, poll, strict, population):
    """Swap up to two unlocked entries at a time. Consider all candidates in
    the initial greedy solve. Bound the additional search by bit-plane traffic.
    """
    bounded=len(chosen)>LARGE_PLAN_LIMIT
    if not chosen:
        return chosen,None
    if not pool:
        return chosen,None
    if strategy not in ("local","fewest","volume","quality"):
        return chosen,None

    def key(rows,levels,cost,quality):
        covered=levels[-1].bit_count()
        met=covered>=required and (not gap_ok or gap_ok(levels[-1]))
        n,d,unknown,total=cost
        if strategy=="volume":
            price=(-unknown,-total,-d,-n)
        elif strategy=="quality":
            price=(quality,-d,-n)
        else:
            price=((-d,-n) if strategy=="local" else (-n,-d))+(-unknown,-total)
        partial=sum(bits.bit_count() for bits in levels[:-1]) if not met else 0
        return (met,0 if met else covered,partial,*price,covered,
                population(levels[-1]) if population else 0,-len(rows),quality)

    layers,quality=assess_trial(chosen)
    base=levels=layers
    initial=costs(chosen,prepaid,local,sizes)
    best_cost=initial
    incumbent=key(chosen,layers,initial,quality)
    checks=changes=0
    # Two local improvement rounds. The caps limit only the optional refinement,
    # never the measured coverage or eligibility of the primary candidate set.
    size=max(1,sum(v.bit_length() for v in layers)//8)
    limit=min(1024,EXCHANGE_BYTES//(size*len(chosen)))
    if strict or gap_ok or bounded:
        limit=min(limit,128)
    original=chosen
    before=set(e.key for e in original)
    for _ in range(2):
        if not limit:
            break
        free=[entry for entry in chosen if entry.key not in forced]
        if not free:
            break
        if bounded:
            # Charge only the files actually freed by removing that entry.
            uses=Counter(s for e in chosen for s in e.scenes)
            def weak(e):
                released=[s for s in e.scenes if uses[s]==1 and s not in prepaid and s not in local]
                return -len(released),-sum(sizes.get(s) or 0 for s in released),e.quality
            free=nsmallest(16,free,key=weak)
        current={e.key for e in chosen}
        def candidates():
            for idx,e in enumerate(chain(pool,original)):
                if not idx%2048:
                    poll()
                if e.key not in current:
                    yield e
        # Retain both lower-cost and higher-quality alternatives.
        n=4 if bounded else 16
        shortlist=dict.fromkeys(nsmallest(n,candidates(),key=lambda e:(costs([e],prepaid,local,sizes)[1:],-e.quality)))
        shortlist.update(dict.fromkeys(nsmallest(n,candidates(),key=lambda e:-e.quality)))
        winner=None
        def subsets(items):
            return combinations(items,1) if bounded else chain(combinations(items,1),combinations(items,2))
        for removed in subsets(free):
            kept=[e for e in chosen if e not in removed]
            for added in subsets(shortlist):
                if checks>=limit:
                    break
                checks+=1
                if not checks%16:
                    poll()
                trial=[*kept,*added]
                cost=costs(trial,prepaid,local,sizes)
                if budget is not None and (cost[2] or cost[3]>budget):
                    continue
                trial_levels,quality=assess_trial(trial)
                # A local exchange must not open a new rejected gap, reduce
                # a satisfied coverage target or bypass a manual lock.
                if gap_ok and gap_ok(levels[-1]) and not gap_ok(trial_levels[-1]):
                    continue
                rank=key(trial,trial_levels,cost,quality)
                if rank>incumbent:
                    incumbent=rank
                    winner=trial
                    levels=trial_levels
                    best_cost=cost
            if checks>=limit:
                break
        if winner is None:
            break
        chosen=winner
        changes+=1
        if checks>=limit:
            break
    after=set(e.key for e in chosen)
    return chosen,dict(checked=checks,bounded=bounded,limit=limit,rounds=changes,removed=sorted(before-after),added=sorted(after-before),
                       before=base[-1].bit_count(),after=levels[-1].bit_count(),
                       downloads=[initial[1],best_cost[1]],bytes=[initial[3],best_cost[3]],
                       unknown=[initial[2],best_cost[2]])
