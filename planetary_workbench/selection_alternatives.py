"""按已通过筛选的候选比较计算负担和逐对替代范围，不改变主方案。"""
from collections import Counter

from .selection_solver import exposure, observation, union


def image_pixels(row):
    source = row.get("raw_metadata") or {}
    try:
        width = int(source["line_samples"])
        height = int(source["lines" if row.get("instrument") == "ShadowCam" else "image_lines"])
        if 0 < width <= 1_000_000 and 0 < height <= 1_000_000:
            return width * height
    except (ValueError, KeyError, TypeError, OverflowError):
        pass
    return None


def workload(pixels, scenes, chosen):
    """去重全幅输入 + 按像对重复的两景全幅。只是相对规模，尚未引入裁窗。"""
    inputs = [pixels.get(s) for s in scenes]
    pairs = [pixels.get(s) for entry in chosen if len(entry.scenes)==2 for s in entry.scenes]
    return dict(input_mpx=round(sum(inputs)/1e6,4) if all(inputs) else None,
                stereo_mpx=round(sum(pairs)/1e6,4) if all(pairs) else None,
                missing_dimensions=sum(not v for v in inputs))


def _exposure_loss(grid, pair, chosen, masks, repeat, enough, options, *, disjoint=False,poll=lambda:None):
    """仅按原达标格核算。假设一次曝光整体不可用，另一端也可能牵连多对。"""
    for scene in pair.scenes:
        failed = exposure(scene)
        active = [e for e in chosen if all(exposure(s) != failed for s in e.scenes)]
        planes = union(active, masks, repeat,disjoint=disjoint,poll=poll)
        lost = enough & ~planes[-1]
        repairable = lost & planes[-2] if repeat > 1 else lost
        for _, info, alt in options:
            blocked = any(exposure(s) == failed for s in alt.scenes)
            gain = 0
            if not blocked and repairable:
                gain = repairable & alt.bits(masks)
                if disjoint:
                    gain &= union([*active,alt],masks,repeat,disjoint=True,poll=poll)[-1]
                # 其他左右条带组合已经覆盖的位置不增加同一曝光对的计数。
                family = observation(alt)
                if family:
                    for peer in active:
                        if observation(peer) == family:
                            gain &= ~peer.bits(masks)
            info.setdefault("outages", []).append(dict(
                exposure=failed, affected=len(chosen)-len(active), blocked=blocked,
                loss=grid.percent(lost), remaining=grid.percent(lost & ~gain)))


def substitutes(grid, result, candidates, masks, local, sizes, controls, budget, poll, *, keep=None):
    """替代单个失败像对时，计算维持次数所需的像元、可补部分、相关性和替代后的去重成本。"""
    chosen = result["chosen"]
    if not chosen or len(chosen[0].scenes) != 2:
        return []
    selected = {frozenset(e.scenes) for e in chosen}
    refs = Counter(s for e in chosen for s in e.scenes)
    repeat = len(result["layers"])
    strict = result.get("disjoint") and repeat>1
    enough = result["layers"][-1]
    # 多一层区分冗余覆盖和某像对独占的门槛贡献。
    critical = 0 if strict else enough & ~union(chosen,masks,repeat+1)[-1]
    families = {e.key:observation(e) for e in chosen}
    items = []
    for pair in chosen:
        poll()
        retained = {}
        for peer in chosen:
            family = families[peer.key]
            if family and peer.key != pair.key:
                retained[family] = retained.get(family,0) | peer.bits(masks)
        needed = pair.bits(masks) & critical & ~retained.get(families[pair.key],0)
        if strict:
            from .selection_matching import Matching
            rest=Matching.build((v for v in chosen if v is not pair),masks,repeat,poll)
            needed=enough & ~rest.layers[-1]
        # 即使区域已经冗余，仍可按该对原覆盖范围寻找替代。
        reference = needed or pair.bits(masks)
        others = {s for s,n in refs.items() if n>int(s in pair.scenes)} | controls
        retained_size = sum(sizes.get(s) or 0 for s in others-local)
        retained_unknown = sum(sizes.get(s) is None for s in others-local)
        # 分开保留共用左端、右端、两端同曝光条带和无共用曝光的候选。
        best = {}
        prior=(keep or {}).get(frozenset(pair.scenes),{})
        retained_alternatives=[]
        for i, other in enumerate(candidates):
            if i % 1024 == 0:
                poll()
            if len(other.scenes) != 2 or frozenset(other.scenes) in selected:
                continue
            overlap = other.bits(masks) & reference
            if overlap and retained:
                overlap &= ~retained.get(observation(other),0)
            if not overlap:
                continue
            if strict and needed:
                overlap &= rest.add(other,masks,commit=False)
                if not overlap:
                    continue
            group = {exposure(r) for r in other.scenes}
            if len(group) < 2:
                continue
            shared = tuple(s for s in pair.scenes if exposure(s) in group)
            added = set(other.scenes) - others - local
            all_bytes = retained_size + sum(sizes.get(s) or 0 for s in added)
            unspecified = retained_unknown + sum(sizes.get(s) is None for s in added)
            within = budget is None or (not unspecified and all_bytes<=budget)
            rank = (within, overlap.bit_count(), -len(added), -unspecified, -all_bytes, other.quality)
            pinned=prior.get(frozenset(other.scenes)) if prior else None
            if pinned is None and shared in best and rank <= best[shared][0]:
                continue
            option = (rank, dict(key=other.key, scenes=list(other.scenes),
                shared=list(shared), replace_percent=100*overlap.bit_count()/reference.bit_count(),
                remaining_loss=grid.percent(needed & ~overlap), quality=round(other.quality,2),
                angle=other.angle, sigma_m=other.sigma_m, within_budget=within, downloads=len(added),
                bytes=all_bytes, unknown_sizes=unspecified, new_downloads=sorted(added-set(refs))), other)
            if pinned is not None:
                option[1]["prior_below"]=pinned
                retained_alternatives.append(option)
            if shared not in best or rank>best[shared][0]:
                best[shared]=option
        if best:
            unique={row[1]["key"]:row for row in (*best.values(),*retained_alternatives)}
            options=sorted(unique.values(),key=lambda z:z[0],reverse=True)
            _exposure_loss(grid, pair, chosen, masks, repeat, enough, options,disjoint=strict,poll=poll)
            items.append(dict(key=pair.key, critical_percent=grid.percent(needed),
                              alternatives=[v for _,v,_ in options]))
    return items


def supplements(grid, result, candidates, masks, local, sizes, controls, budget, poll, *, sites=()):
    """Keep the plan fixed. Rank additions on deficient cells using distinct exposures only."""
    from .selection_solver import additional

    planes = result["layers"]
    missing = grid.inside & result["reachable"] & ~planes[-1]
    if not missing:
        return []
    one_short = planes[-2] if len(planes) > 1 else missing
    strict = result.get("disjoint") and len(planes)>1
    if strict:
        from .selection_matching import Matching
        active=Matching.build(result["chosen"],masks,len(planes),poll)
    retained, selected = {}, set()
    for c in result["chosen"]:
        selected.add(tuple(sorted(c.scenes)))
        additional(c, c.bits(masks), retained, commit=True)
    owned = set(result["scenes"]) | set(controls)
    paid = owned - local
    unknown = sum(sizes.get(s) is None for s in paid)
    base = sum(sizes.get(s) or 0 for s in paid)
    exposures = {exposure(s) for s in result["scenes"]}
    # Keep a bounded shortlist. Do not retain a copy of every candidate's raster.
    best, by_site = {}, {}
    regional = [(i, site) for i,site in enumerate(sites) if site and site != missing]
    for i, entry in enumerate(candidates):
        if i % 1024 == 0:
            poll()
        if len({exposure(s) for s in entry.scenes}) != len(entry.scenes) or tuple(sorted(entry.scenes)) in selected:
            continue
        bits = (active.add(entry,masks,commit=False) if strict else
                additional(entry, entry.bits(masks), retained)) & missing
        if not bits:
            continue
        added = set(entry.scenes) - owned - local
        cost = sum(sizes.get(s) or 0 for s in added)
        unspecified = sum(sizes.get(s) is None for s in added)
        within = budget is None or (not unknown and not unspecified and base + cost <= budget)
        shared = [s for s in entry.scenes if exposure(s) in exposures]
        complete = bits & one_short
        gain, support = complete.bit_count(), bits.bit_count()
        rank = (within, gain, support, -len(added), -unspecified, -cost, entry.quality)
        # Always expose the best zero-download option and a non-shared alternative.
        pools = ["area", "reuse" if not added else "download"]
        if all(s in local for s in entry.scenes):
            pools.append("local")
        if not shared:
            pools.append("distinct")
        if not within:
            pools.append("budget")
        option = (rank, entry, bits, complete, shared, added, cost, unspecified, within)
        for pool in pools:
            if pool not in best or rank > best[pool][0]:
                best[pool] = option
        # Compare every eligible candidate on each highlighted component before
        # truncating the shortlist. A small isolated gap can have a unique source.
        for number, site in regional:
            overlap = bits & site
            if not overlap:
                continue
            local_rank = (within, (complete & overlap).bit_count(), overlap.bit_count(),
                          -len(added), -unspecified, -cost, entry.quality, gain)
            if number not in by_site or local_rank > by_site[number][0]:
                by_site[number] = (local_rank, option)
    shortlist = [*best.values(), *(row for _,row in by_site.values())]
    answers = {}
    for _, entry, bits, complete, shared, added, cost, unspecified, within in sorted(
            shortlist, key=lambda row:row[0], reverse=True):
        if entry.key in answers:
            continue
        answers[entry.key] = dict(
            key=entry.key, scenes=list(entry.scenes), shared=shared, angle=entry.angle, sigma_m=entry.sigma_m,
            gain=grid.percent(complete), support=grid.percent(bits), coverage=grid.percent(planes[-1] | complete),
            new_downloads=sorted(added), bytes=cost, unknown_sizes=unspecified,
            total_bytes=base+cost, total_unknown=unknown+unspecified, within_budget=within,
            local=sorted(set(entry.scenes) & local), footprint=bits,
            sites=[dict(index=i, support=(site & bits).bit_count(), complete=(site & complete).bit_count())
                   for i,site in enumerate(sites,1)])
    return list(answers.values())


def backup_groups(plan, requests):
    """Resolve opaque IDs against this exact proposal. A standby is never a primary vote."""
    from .domain import ValidationError
    from .production_pairs import MAX_PAIRS
    if not isinstance(requests,list):
        raise ValidationError("请选择当前推荐方案中的备用像对")
    if not requests:
        return []
    # Bound this request independently of the number of scheduled runs.
    if len(requests)>MAX_PAIRS:
        raise ValidationError(f"每份方案最多保留 {MAX_PAIRS} 对备用，请减少备用或分区")
    chosen={p["key"]:p for p in plan["groups"]}
    options={(p["key"],a["key"]):a for p in plan["alternatives"] for a in p["alternatives"]}
    used={frozenset(p["scenes"]) for p in chosen.values()}
    backups=[]
    for req in requests:
        if (not isinstance(req,dict) or set(req)!={"primary","pair","below"}
                or not isinstance(req["primary"],str) or not isinstance(req["pair"],str)):
            raise ValidationError("请为备用对指定当前方案中的主对与启用门槛")
        entry=options.get((req["primary"],req["pair"]))
        if not entry or req["primary"] not in chosen or len(entry["scenes"])!=2:
            raise ValidationError("备用像对与主对不对应，请重新计算并选择")
        pair=frozenset(entry["scenes"])
        if len(pair)!=2 or pair in used:
            raise ValidationError("同一像对只能使用一次，不能给多个主对重复分配")
        used.add(pair)
        below=req["below"]
        if type(below) not in (int,float) or not 0<=below<=100:
            raise ValidationError("主对 DEM 覆盖率门槛须为 0–100%，填 0 仅在失败时启用")
        backups.append(dict(primary=req["primary"],key=entry["key"],scenes=list(entry["scenes"]),
                            below=float(below),shared=entry["shared"],replace_percent=entry["replace_percent"],
                            remaining_loss=entry["remaining_loss"],angle=entry.get("angle"),
                            sigma_m=entry.get("sigma_m")))
        if "outages" in entry:
            backups[-1]["outages"] = entry["outages"]
    return backups


def with_backups(plan,requests,budget):
    """Charge the union including controls, and validate all files again when applying."""
    from .domain import ValidationError
    from .control_graph import MAX_IMAGES
    from .production_pairs import MAX_PAIRS
    backups=backup_groups(plan,requests)
    if not backups:
        return plan
    items={i["scene"]:dict(i,roles=list(i["roles"])) for i in plan["items"]}
    for backup in backups:
        for scene in backup["scenes"]:
            if scene not in items:
                if scene not in plan.get("reserve_items",{}):
                    raise ValidationError("备用影像详情已过期，请重新计算")
                item=plan["reserve_items"][scene]
                items[scene]=dict(item,roles=list(item["roles"]))
            if "备用" not in items[scene]["roles"]:
                items[scene]["roles"].append("备用")
    # The UI packs several complete groups per run. One primary, all of
    # its fallbacks and every bridge/anchor must always fit the same run.
    pins={s for s,v in items.items() if {"桥接","锚定"}.intersection(v["roles"])}
    standby={}
    for backup in backups:
        standby.setdefault(backup["primary"],[]).append(backup)
    for group in plan["groups"]:
        refs=pins.union(group["scenes"])
        options=standby.get(group["key"],[])
        for backup in options:
            refs.update(backup["scenes"])
        if len(refs)>MAX_IMAGES or len(options)+1>MAX_PAIRS:
            raise ValidationError(f"单组主备像对及桥接、锚定景超过 {MAX_IMAGES} 景或 {MAX_PAIRS} 对，请减少备用或连接景")
    pending=[v for v in items.values() if not v["local"]["available"]]
    total=sum(v["size"] or 0 for v in pending)
    unknown=sum(v["size"] is None for v in pending)
    if budget is not None and (unknown or total>budget):
        raise ValidationError("保留主对和备用后大小未知或超出下载预算，请减少备用或重新设置预算")
    return dict(plan,items=list(items.values()),backups=backups,count=len(items),downloads=len(pending),
                unknown_sizes=unknown,bytes=total)
