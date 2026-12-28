"""Second-pass limits for false light/dark bands on a frozen display mosaic.

No light metadata are inferred from display pixels. The optional illuminated
branch follows confirmed crossing edges. With no illumination maps we protect
profile reversals instead. All radiometric inputs and labels remain unchanged.
"""
from collections import Counter

import numpy as np
from osgeo import gdal

if __package__:
    from . import dom_transition as base, production_raster as geo, terrain_raster as tr
else:
    import dom_transition as base
    import production_raster as geo
    import terrain_raster as tr


VERSION = 2
# Frozen base pass + a separate read of its results. The latter needs 11 px
# of propagation, 31 px across profiles, three 8x8-px relaxation passes, two
# rollback checks and 50 px for the diagnostic profiles. Include seam normals.
HALO = 304
TOL = .01
DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))
FLAGS = dict(seed=1, detached=2, limited=4, reverted=8, profile_turn=16, increased=32)
PARAMETERS = dict(halo_px=HALO, inner_px=12, profile_px=16, budget=1.75, step=2.5,
                  rollback_passes=2, edge_tolerance=TOL, peak_prominence=2.,
                  unguided_prominence=4., profile_scales=[4,7,10,13], offset_scales=[5,8,11,14],
                  offset_fraction=.4, distance="chessboard", base=base.PARAMETERS)


def adjacent(labels, dy, dx):
    h, w = labels.shape
    y0, x0 = max(0,-dy), max(0,-dx)
    y1, x1 = min(h,h-dy), min(w,w-dx)
    first = np.s_[y0:y1, x0:x1]
    second = np.s_[y0+dy:y1+dy, x0+dx:x1+dx]
    return first, second


def cuts(categories, near=None):
    """Each oriented cut with a different nonzero category at the two ends."""
    h, w = categories.shape
    for dy, dx in DIRECTIONS:
        a, b = adjacent(categories, dy, dx)
        good = (categories[a] != 0) & (categories[b] != 0) & (categories[a] != categories[b])
        if near is not None:
            good &= near[a] | near[b]
        y, x = np.nonzero(good)
        p = y*w+x+max(0,-dx)
        q = p+dy*w+dx
        yield p, q, dy, dx


def edge_pair(edges):
    return tuple(np.concatenate([e[i] for e in edges[:2]]) for i in (0,1))


def spread(source, d, seeds, guard, *, radius=12):
    """Propagate only along like-signed shifts of the same primary exposure."""
    source = np.where(guard==0,source,0)
    available = (source != 0) & (d != 0)
    if not np.any(seeds & available):
        return np.zeros_like(d)
    graph = []
    w = d.shape[1]
    for dy, dx in DIRECTIONS:
        a, b = adjacent(source, dy, dx)
        ok = (source[a] == source[b]) & (d[a]*d[b] > 0) & available[a] & available[b]
        if dy and dx:
            # A diagonal may not pass through a protected pixel or a gap.
            ok &= source[adjacent(source, dy, -dx)[0]] == source[a]
            ok &= source[adjacent(source, dy, -dx)[1]] == source[a]
        y, x = np.nonzero(ok)
        u = y*w+x+max(0,-dx)
        graph.append((u,u+dy*w+dx))
    amplitude = np.abs(d).ravel()
    current = np.where(seeds.ravel(),amplitude,0.)
    kernel = base.smooth(1.-np.arange(radius)/radius)
    for k in range(1,radius):
        later = current.copy()
        ratio = kernel[k]/kernel[k-1]
        for p,q in graph:
            # Each oriented edge list contains unique origins and targets.
            later[p] = np.maximum(later[p],current[q]*ratio)
            later[q] = np.maximum(later[q],current[p]*ratio)
        current = np.minimum(amplitude,later)
    return np.copysign(current.reshape(d.shape),d)


def margins(p, shape, dy, dx):
    """Numbers of samples available either side, counting the two endpoints."""
    h,w = shape
    y,x = np.divmod(p,w)
    if dx == 0:
        return y+1,h-y-1
    a,b = (x+1,w-x-1) if dx > 0 else (w-x,x)
    if dy:
        a,b = np.minimum(a,y+1), np.minimum(b,h-y-1)
    return a,b


def straddle(z, d, label, edges):
    """Budget positive and negative changes separately, including diagonals.

    Labels may change inside a profile but no window may span a void.
    """
    cap = np.abs(d.ravel())
    change, values, keep = d.ravel(), z.ravel(), label.ravel()
    for p, q, dy, dx in edges:
        step = dy*label.shape[1]+dx
        left, right = margins(p,label.shape,dy,dx)
        for k in range(2,17):
            take = (left >= k) & (right >= k)
            p, q, left, right = p[take],q[take],left[take],right[take]
            take = (keep[p-(k-1)*step]!=0) & (keep[q+(k-1)*step]!=0)
            p, q, left, right = p[take],q[take],left[take],right[take]
            if not len(p):
                break
            for n in range(0,len(p),8192):
                ids = p[n:n+8192,None]+np.arange(1-k,k+1)*step
                x = values[ids].astype("f8")
                before = x[:,:k].sum(1)-x[:,k:].sum(1)
                diff = change[ids]
                diff[:,k:] *= -1.
                for sign in (-1.,1.):
                    amount = np.maximum(sign*diff,0.)
                    total = amount.sum(axis=1,dtype="f8")
                    budget = 1.75*k+.75*np.maximum(-sign*before,0.)
                    over = total>budget
                    if not over.any():
                        continue
                    mask = amount[over]>0
                    scaled = amount[over]*(budget[over]/total[over])[:,None]
                    np.minimum.at(cap,ids[over][mask],scaled[mask])
    return np.copysign(cap.reshape(d.shape),d)


def groups(z, adjustment, label, edges, scales, fraction):
    """Six complete groups along each profile. The crossing lies after p."""
    for p, q, dy, dx in edges:
        if not len(p):
            continue
        step = dy*label.shape[1]+dx
        left, right = margins(p,label.shape,dy,dx)
        for k in scales:
            phase = round(fraction*k)
            valid = (left>=3*k-phase) & (right>=3*k+phase)
            start = p[valid]
            for n in range(0,len(start),4096):
                origin = start[n:n+4096]
                ids = origin[:,None]+step*np.arange(1-3*k+phase,1+3*k+phase)
                ok = np.all(label.ravel()[ids]!=0,axis=1)
                if not ok.any():
                    continue
                ids = ids[ok].reshape(-1,6,k)
                before = z.ravel()[ids].mean(2,dtype="f8")
                change = adjustment.ravel()[ids].mean(2,dtype="f8")
                yield origin[ok],step,ids,np.diff(before,axis=1),np.diff(before+change,axis=1)


def reversals(z, d, label, edges):
    """No illumination maps. Only reduce shifts that introduce a large turn."""
    scale = np.ones(label.size,"f8")
    for fraction in (0.,.5):
        for _,_,ids,a,b in groups(z,d,label,edges,range(3,17),fraction):
            i,j = np.nonzero((a*b<=0)&(np.abs(b)>2.5))
            if len(i):
                ratio = (np.abs(a[i,j])+2.5)/np.abs(b[i,j]-a[i,j])
                for side in (j,j+1):
                    np.minimum.at(scale,ids[i,side],ratio[:,None])
    return d*scale.reshape(d.shape)


def peaks(z, d, label, edges, flags, core, threshold, reference):
    """Flag endpoints of profiles with new extrema, not inferred bad samples.

    Multiple scales can hit the same edge. Attribute counts to its first
    endpoint so that tile boundaries cannot change the totals.
    """
    selected = np.zeros(label.shape,bool)
    selected[core] = True
    stats = Counter()
    for key,scales,fraction in (("axis",PARAMETERS["profile_scales"],0.),
                                ("offset",PARAMETERS["offset_scales"],.4)):
        for p,step,ids,a,b in groups(z,d,label,edges,scales,fraction):
            if reference is not None:
                ref = a+np.diff(reference.ravel()[ids].mean(2,dtype="f8"),axis=1)
                initial = (ref[:,1:]*ref[:,:-1]<0)&(np.minimum(np.abs(ref[:,1:]),np.abs(ref[:,:-1]))>threshold)
            old = a[:,1:]*a[:,:-1]>=0
            new = (b[:,1:]*b[:,:-1]<0)&(np.minimum(np.abs(b[:,1:]),np.abs(b[:,:-1]))>threshold)
            turn = old&new
            inside = selected.ravel()[p]
            stats[key+"_tests"] += int(np.count_nonzero(inside))*4
            stats[key+"_monotone"] += int(np.count_nonzero(old[inside]))
            if reference is not None:
                stats[key+"_initial"] += int(np.count_nonzero((old&initial)[inside]))
            stats[key+"_hits"] += int(np.count_nonzero(turn[inside]))
            hit = p[turn.any(axis=1)]
            flags.ravel()[hit] |= FLAGS["profile_turn"]
            flags.ravel()[hit+step] |= FLAGS["profile_turn"]
    return stats


def apply(z, original, label, guard, sensor, light, core=np.s_[:,:]):
    """Return display offset and audit flags relative to the first pass.

    Input offset and protection are frozen by the first pass. Output can only
    retain or reduce that offset. No source switching, filling or new blending.
    """
    guided = light is not None
    qa = np.zeros(label.shape,dtype="u4")
    d = original.astype("f8")
    edges = list(cuts(sensor[label]))
    p,q = edge_pair(edges)
    if not len(p):
        if original[core].any():
            raise ValueError("缺少初版过渡所需的跨传感器接缝，请重新融合")
        return np.zeros_like(original),qa
    before = np.abs(z.ravel()[p]-z.ravel()[q])

    def jump(x):
        # Measure the actual Float32 output, including quantization.
        after = np.clip(z+x.astype("f4"),0.,255.).ravel()
        return np.abs(after[p]-after[q])-before

    if guided:
        seed = np.zeros(label.shape,bool)
        ok = (guard.ravel()[p]==0)&(guard.ravel()[q]==0)&(jump(d)<-TOL)
        seed.ravel()[p[ok]] = seed.ravel()[q[ok]] = True
        qa[seed] |= FLAGS["seed"]
        d = spread(label,d,seed,guard)
        qa[(original!=0)&(d==0)] |= FLAGS["detached"]
        d = straddle(z,d,label,edges)
    else:
        d = reversals(z,d,label,edges)
    d = base.limits(z,d,label)
    if guided:
        for _ in range(PARAMETERS["rollback_passes"]):
            reject = jump(d)>TOL
            if not reject.any():
                break
            ends = np.r_[p[reject],q[reject]]
            qa.ravel()[ends] |= FLAGS["reverted"]
            d.ravel()[ends] = 0.
            d = base.limits(z,d,label)
    result = d.astype("f4")
    raised = jump(result)>TOL
    for idx in (p[raised],q[raised]):
        qa.ravel()[idx] |= FLAGS["increased"]
    qa[(np.abs(result)<np.abs(original))&((qa&(FLAGS["reverted"]|FLAGS["detached"]))==0)] |= FLAGS["limited"]
    if (np.any((guard!=0)&(result!=0)) or np.any(np.abs(result)>np.abs(original)) or
            np.any(result*original<0) or np.any((label==0)&(qa!=0))):
        raise ValueError("明暗带保护改变了原保护区或放大了偏移，请关闭此选项后复核")
    return result,qa


def diagnostic(z, original, result, label, sensor, light, qa, core):
    edges = list(cuts(sensor[label]))
    p,q = edge_pair(edges)
    if light is not None:
        # Sample only near visible sensor crossings. Zero/unknown lighting
        # cannot define a physical shadow boundary.
        seeds = np.zeros(label.shape,bool)
        seeds.ravel()[p] = seeds.ravel()[q] = True
        regions = np.where((label!=0)&np.isin(light,(1,2,4)),light,0)
        boundaries = cuts(regions,base.distance(seeds)<=12)
        inspections = list(boundaries)
    else:
        inspections = edges
    return peaks(z,result,label,inspections,qa,core,2. if light is not None else 4.,original)



def read_window(layers, outer, sensor, direct=False):
    """Read the frozen first pass with the display mask as sole validity gate."""
    names = ("unadjusted","source","tone_guard") if direct else ("unadjusted","source","tone_initial","tone_guard")
    arrays = []
    for name in names + (("illumination",) if "illumination" in layers else ()):
        a,valid = geo.pixels(layers[name],outer)
        if arrays and not np.array_equal(ok,valid):
            raise ValueError("明暗带复核的来源、照明或亮度图与判读图有效区不同")
        ok = valid
        arrays.append(np.where(ok,a,0))
    z,source = arrays[:2]
    initial = None if direct else arrays[2]
    guard = arrays[len(names)-1]
    if (np.any(ok&((source<1)|(source>=len(sensor)))) or np.any((z<0)|(z>255))
            or not direct and (np.any((guard!=0)&(initial!=0)) or np.any(np.abs(initial)>base.MAX_OFFSET))):
        raise ValueError("过渡偏移、原值或保护状态无效，请检查正射和选景")
    return z,initial,source,guard,(arrays[-1] if len(arrays)>len(names) else None),ok


def compute(layers,outer,core,sensor):
    z,initial,source,guard,light,ok = read_window(layers,outer,sensor)
    d,qa = apply(z,initial,source,guard,sensor,light,core)
    stats = diagnostic(z,initial,d,source,sensor,light,qa,core)
    return dict(product=np.clip(z+d,0.,255.),tone_shift=d,tone_review=qa),ok,stats


def profile_tiles(grid, edge, margin, affected=None):
    """Coalesce only cores with identical reads and the same rework decision.

    The halo can be wider than a small mosaic. Repeated reads would then run
    every profile test on the entire image for each core. Join adjacent
    intervals whose clipped bounds agree on both axes. No change to the
    read extent, peak working set, upstream tiling or parent reuse mask.
    """
    def intervals(axis, length):
        previous = None
        for pos in range(0, length, edge):
            end = min(pos + edge, length)
            changed = (affected is None or
                       pos < affected[axis] + affected[axis+2] and affected[axis] < end)
            key = max(0, pos - margin), min(length, end + margin), changed
            if key != previous:
                if previous is not None:
                    yield start, pos, *previous[:2]
                start, previous = pos, key
        if previous is not None:
            yield start, length, *previous[:2]

    for y, end_y, top, bottom in intervals(1, grid["height"]):
        for x, end_x, left, right in intervals(0, grid["width"]):
            win = x, y, end_x - x, end_y - y
            outer = left, top, right - left, bottom - top
            core = slice(y - top, end_y - top), slice(x - left, end_x - left)
            yield win, outer, core


def generate(req,inputs,files,edge,reuse,op,*,direct=None):
    """All analysis is tile-local with a fixed dependency halo, no global fitting."""
    if __package__:
        from . import rework_raster as patch
    else:
        import rework_raster as patch
    grid = req["grid"]
    layers = {}
    flags = direct.FLAGS if direct else FLAGS
    margin = direct.HALO if direct else HALO
    evaluate = direct.compute if direct else compute
    for role,stem,kind,unit in (("product","display","display_dom","display"),
                                ("tone_shift","display-offset","display_offset","display"),
                                ("tone_review","display-review","display_review",None)):
        name = stem+".tif"
        ds = tr.layer(name,grid,kind,req["run_id"],gdal.GDT_Float32 if unit else gdal.GDT_UInt32,unit)
        ds.SetMetadataItem("DISPLAY_TRANSITION_VERSION",str(direct.VERSION if direct else VERSION))
        ds.SetMetadataItem("DISPLAY_PARENT","before-transition.tif")
        if direct and direct.PARAMETERS.get("protect_peaks"):
            ds.SetMetadataItem("PEAK_PROTECTION_MAX_SHIFT",str(direct.PARAMETERS["protected_offset"]))
        if not direct:
            ds.SetMetadataItem("INITIAL_OFFSET","display-initial.tif")
        layers[role] = ds
        files.append([name,role])
    ds = None
    old = {k:tr.aligned(op["files"][k],grid) for k in layers} if reuse else {}
    frozen = {k:tr.aligned(v+".tif",grid) for k,v in (
        ("unadjusted","before-transition"),("source","source"),
        ("tone_guard","display-protection"))}
    if not direct:
        frozen["tone_initial"] = tr.aligned("display-initial.tif",grid)
    guided = bool(req["options"].get("sun_guided"))
    if guided:
        frozen["illumination"] = tr.aligned("selected-illumination.tif",grid)
    sensor = np.asarray([0]+[1 if im.meta["sensor"]=="nac" else 2 for im in inputs],dtype="u1")
    counts = Counter(dict.fromkeys(flags,0))
    diagnostics = Counter()
    for win,outer,core in profile_tiles(grid,edge,margin,op["affected"] if reuse else None):
        if reuse and not patch.overlaps(win,op["affected"]):
            # A parent is already checked for content and compatible settings.
            # Count its profiles again because a profile can cross a tile edge.
            for role,dest in layers.items():
                dest.GetRasterBand(1).WriteArray(old[role].ReadAsArray(*win),*win[:2])
            z,initial,label,guard,light,valid = read_window(frozen,outer,sensor,bool(direct))
            d = np.where(valid,old["tone_shift"].ReadAsArray(*outer),0)
            qa = np.where(valid,old["tone_review"].ReadAsArray(*outer),0)
            info = diagnostic(z,initial,d,label,sensor,light,qa,core)
        else:
            values,valid,info = evaluate(frozen,outer,core,sensor)
            qa = values["tone_review"]
            for role,dest in layers.items():
                tr.write(dest,*win[:2],values[role][core],valid[core])
        diagnostics.update(info)
        for key,bit in flags.items():
            counts[key] += int(np.count_nonzero(qa[core]&bit))
    dest = None
    for k in list(layers):
        layers.pop(k).FlushCache()
    return dict(guided=guided,flags=flags,counts=dict(counts),diagnostics=dict(diagnostics),
                threshold=2. if guided else 4.,parent="unadjusted" if direct else "tone_initial")

