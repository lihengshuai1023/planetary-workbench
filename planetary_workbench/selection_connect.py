"""Check bounded changes to the mapping images against complete tie routes."""
from collections import Counter
from heapq import nsmallest
from .selection_bridges import topology
from .selection_solver import exposure


def refine(chosen,forced,evaluate,*,analyze,candidates,masks,anchors,local,edges,sizes,budget,
           strategy,scene_count,poll):
    """Swap one primary image/pair at a time, preserving *every* support plane.

    The coverage solver supplies its own evaluator, including exposure-family
    deduplication, independent-pair matching, visibility and precision masks.
    The same bridge search scores both the old and the proposed portfolios.
    """
    def scenes(entries):
        return {s for e in entries for s in e.scenes}

    def snapshot(entries):
        main=scenes(entries)
        plan=analyze(main)
        net=plan["connection"]
        return dict(measured=net["measured"],remaining=net["remaining"],pending=net["pending"],
                    count=len(main|anchors|set(plan["recommended"])),
                    downloads=net["downloads"],bytes=net["bytes"],unknown_sizes=net["unknown_sizes"])

    def rank(state):
        # Never count an overlap candidate as an observed control link.
        goal=(state["remaining"],state["measured"],state["pending"])
        price=(state["downloads"],state["count"])
        size=(state["unknown_sizes"],state["bytes"])
        if strategy=="local":
            return goal+price+size
        if strategy=="fewest":
            return goal+price[::-1]+size
        if strategy=="volume":
            return goal+size+price
        return goal

    now=initial=snapshot(chosen)
    report=dict(before=initial,after=initial,checked=0,trials=0,rounds=0,bounded=False,
                removed=[],added=[])
    if initial["count"]<2 or (initial["measured"]==1 and initial["count"]==len(scenes(chosen)|anchors)):
        return chosen,report
    if all(e.key in forced for e in chosen):
        report["locked"]=True
        return chosen,report
    original={e.key for e in chosen}
    known=Counter(s for edge in edges for s in edge)
    levels=evaluate(chosen)
    traffic=sum(max(1,(bits.bit_length()+7)//8) for bits in levels)*len(chosen)
    checks=min(256,(96*1024**2)//traffic)
    # A trial can rebuild the peripheral spatial index. Limit this secondary
    # optimization separately from the complete initial scan of candidates.
    trials=min(32,max(1,2048//scene_count))
    for _ in range(2):
        if report["trials"]>=trials or report["checked"]>=checks:
            report["bounded"]=True
            break
        used={tuple(sorted(e.scenes)) for e in chosen}
        def others():
            for i,e in enumerate(candidates):
                if not i%1024:
                    poll()
                if (tuple(sorted(e.scenes)) not in used and len(e.scenes)==len(chosen[0].scenes)
                        and len({exposure(s) for s in e.scenes})==len(e.scenes)
                        and all(s in masks for s in e.scenes)):
                    yield e
        def preference(e):
            return (-sum(known[s] for s in e.scenes),len(set(e.scenes)-local-anchors),
                    -e.quality,e.key)
        free=[i for i,e in enumerate(chosen) if e.key not in forced]
        order=sorted(free,key=lambda i:(sum(known[s] for s in chosen[i].scenes),chosen[i].quality))
        pool=nsmallest(25,others(),key=preference)
        if len(pool)>24 or len(order)>16:
            report["bounded"]=True
        options=[]
        for other in pool[:24]:
            for index in order[:16]:
                if report["checked"]>=checks:
                    report["bounded"]=True
                    break
                report["checked"]+=1
                if not report["checked"]%16:
                    poll()
                trial=chosen.copy()
                trial[index]=other
                include=scenes(trial)|anchors
                paid=include-local
                amount=sum(sizes.get(s) or float("inf") for s in paid)
                if budget is not None and amount>budget:
                    continue
                tested=evaluate(trial)
                if any(old & ~new for old,new in zip(levels,tested)):
                    continue
                graph=topology(include,edges)
                # A pre-ranking only. Freely shared control inputs, chain
                # costs and the remaining components are checked below.
                options.append(((graph["count"],-graph["edges"],len(paid),amount,
                                 -tested[-1].bit_count(),-other.quality,other.key,index),trial))
        best=now
        winner=None
        for _,trial in sorted(options,key=lambda option:option[0]):
            if report["trials"]>=trials:
                report["bounded"]=True
                break
            poll()
            report["trials"]+=1
            candidate=snapshot(trial)
            if candidate["measured"]>now["measured"] or rank(candidate)>=rank(best):
                continue
            # Avoid spending more for the same number of measured and
            # prospective components just to shorten an unverified path.
            if (strategy=="local" and candidate["downloads"]>now["downloads"]
                    and candidate["remaining"]==now["remaining"] and candidate["measured"]==now["measured"]):
                continue
            winner,best=trial,candidate
        if winner is None:
            break
        chosen,now=winner,best
        report.update(rounds=report["rounds"]+1,after=now)
        levels=evaluate(chosen)
    final={e.key for e in chosen}
    report.update(removed=sorted(original-final),added=sorted(final-original))
    return chosen,report
