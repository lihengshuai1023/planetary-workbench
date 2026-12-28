"""Blocked sampling of immutable DEMs at held-out LOLA footprints.

Invoked by the production worker in the GDAL environment. Inputs contain one
role only. The same coordinates and quadrature are used for every comparison.
"""
import csv
import json
import math
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal

if __package__:
    from . import production_raster as geo, terrain_raster as tr
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import production_raster as geo
    import terrain_raster as tr

STATUS = ("valid", "outside", "edge", "missing_cell", "missing_neighbour")
# Keep the existing per-spot CSV contract. Both mask cases are boundary
# exclusions, not evidence of a gap at a grid centre inside the study area.
MASK_CENTRE, MASK_NEIGHBOUR = 5, 6
FILL = ("stereo", "interpolation", "lola", "mixed", "reviewed",
        "reviewed_interpolation", "reviewed_lola", "reviewed_mixed")
DTYPE = np.dtype([("col","f8"), ("row","f8"), ("height","f8"), ("lat","f8"), ("orbit","i8"),
                  ("cell","i2"), ("solar","f4"), ("slope","f4"), ("tile","i8")])
TILE = 384


def quadrature(diameter):
    """Midpoints of equal-area sectors in three concentric rings."""
    if not diameter:
        return [(0.,0.)]
    result = []
    for i in range(3):
        radius = math.sqrt((i*i+(i+1)**2)/18.)*diameter*.5
        count = 4*(2*i+1)
        for k in range(count):
            angle = ((k+.5)/count)*2*math.pi
            result.append((radius*math.cos(angle), radius*math.sin(angle)))
    return result


def scales(lat, grid):
    """Local map metres per ground metre on the production sphere."""
    if grid["name"] == "Moon_Equidistant_Cylindrical":
        sx = math.cos(math.radians(grid["center_lonlat"][1])) / np.cos(np.deg2rad(lat))
        return sx, np.ones_like(sx)
    pole = 1 if grid["name"] == "Moon_North_Polar" else -1
    k = 2/(1+pole*np.sin(np.deg2rad(lat)))
    return k, k


def interpolate(z, guard, centres_x, centres_y, sx, sy, offsets, area=None):
    """Coordinates are relative to the upper left pixel centre, zero based.

    Require every positive-weight sample to have genuine support. A zero
    coefficient does not make a neighbouring NoData pixel mandatory.
    """
    h,w = z.shape
    x0 = np.floor(centres_x+.5).astype(int)
    y0 = np.floor(centres_y+.5).astype(int)
    status = np.zeros(len(x0), np.uint8)
    provenance = np.zeros_like(status)
    total = np.zeros(len(x0))
    finite = np.isfinite(z)
    status[~finite[y0,x0]] = 3
    if area is not None:
        status[(status==3) & ~area[y0,x0]] = MASK_CENTRE
    for dx,dy in offsets:
        x = centres_x + sx*dx
        y = centres_y + sy*dy
        c = np.floor(x).astype(int)
        r = np.floor(y).astype(int)
        for j,wy in enumerate((1-y+r, y-r)):
            yy = r+j
            for i,wx in enumerate((1-x+c, x-c)):
                xx = c+i
                weight = wx*wy
                use = weight > 1e-12
                inside = (yy>=0)&(xx>=0)&(xx<w)&(yy<h)
                # A missing centre is definitive. Otherwise report a clipped
                # neighbourhood before an interior gap, independent of the
                # order of quadrature points and bilinear contributors.
                status[use&~inside&((status==0)|(status==4))] = 2
                u = np.clip(xx,0,w-1)
                v = np.clip(yy,0,h-1)
                observed = finite[v,u]
                missing = use & inside & ~observed
                status[missing & (status==0)] = 4
                if area is not None and missing.any():
                    # One cause per point. A known mask cut is more specific
                    # than running off the rectangular raster as well.
                    clipped = missing & ((status==2)|(status==4)) & ~area[v,u]
                    status[clipped] = MASK_NEIGHBOUR
                ok = use & observed & inside
                total += np.where(ok,z[v,u]*weight,0.)
                if guard is not None:
                    flags = guard[v,u]
                    if np.any(ok & ~np.isin(flags,[0,1,2,4])):
                        raise ValueError("补缺掩膜与有效 DEM 的范围不一致")
                    provenance |= np.where(ok,flags,0).astype("u1")
    total /= len(offsets)
    total[status!=0] = np.nan
    provenance[status!=0] = 255
    # Filled constituents are never included in the pure-stereo sample set.
    return total, status, provenance


def slopes(z, centres_x, centres_y, sx, sy):
    """Fallback terrain class for laser shots, not a point-survey uncertainty."""
    x = np.floor(centres_x+.5).astype(int)
    y = np.floor(centres_y+.5).astype(int)
    valid = (x>0)&(y>0)&(y<z.shape[0]-1)&(x<z.shape[1]-1)
    slope = np.full(len(x), np.nan)
    xx,yy = x[valid],y[valid]
    dx = .5*(z[yy,xx+1]-z[yy,xx-1])*sx[valid]
    dy = .5*(z[yy+1,xx]-z[yy-1,xx])*sy[valid]
    slope[valid] = np.degrees(np.arctan(np.hypot(dx,dy)))
    return slope


def point_slopes(z, centres_x, centres_y, sx, sy):
    """Ground gradient of the bilinear DEM used to sample external surveys.

    A grid line has two incident patches, a vertex has four. Use the steepest
    one-sided gradient. If any side lacks support, retain the point residual
    but do not use its slope to establish eligibility for a target.
    """
    def incident(v):
        k = round(v)
        if abs(v-k) <= 1e-12:
            return ((k-1, 1.), (k, 0.))
        k = math.floor(v)
        return ((k, v-k),)

    def angle(x, y, scale_x, scale_y):
        worst = 0.
        for i, v in incident(y):
            for j, u in incident(x):
                if i < 0 or j < 0 or i+1 >= z.shape[0] or j+1 >= z.shape[1]:
                    return math.nan
                patch = z[i:i+2, j:j+2]
                if not np.isfinite(patch).all():
                    return math.nan
                (a,b),(c,d) = patch
                dx = ((1-v)*(b-a) + v*(d-c))*scale_x
                dy = ((1-u)*(c-a) + u*(d-b))*scale_y
                worst = max(worst, math.hypot(dx,dy))
        return math.degrees(math.atan(worst))

    # External tables are bounded to 500 points. Laser footprints retain
    # their own reported slope or the centre-based grouping above.
    return np.array([angle(*p) for p in zip(centres_x, centres_y, sx, sy, strict=True)])


def load(req):
    n = req["laser"]["n"]
    grid = req["grid"]
    dx = grid["resolution_m"]
    left,_,_,top = grid["extent"]
    nx = math.ceil(grid["width"]/TILE)
    # Keep survey slopes in double precision through the uncertainty test.
    # Do not increase scratch space for multi-million-shot laser datasets.
    dtype = DTYPE
    if req["options"].get("external"):
        dtype = np.dtype([(k,"f8" if k=="slope" else v) for k,v in DTYPE.descr])
    records = np.memmap("positions.bin", mode="w+", dtype=dtype, shape=(n,))
    found = 0
    with open("spots.csv", newline="", encoding="utf8") as f:
        for p in csv.DictReader(f):
            x,y = float(p["x"]),float(p["y"])
            c,r = (x-left)/dx,(top-y)/dx
            inside = 0<=c<grid["width"] and 0<=r<grid["height"]
            tile = int(r//TILE)*nx+int(c//TILE) if inside else -1
            if not (0 <= int(p["cell"]) < 256 and -25000 <= float(p["height"]) <= 25000):
                raise ValueError("光斑高程或分层位置越界，请核对单位及分组")
            records[found] = (c-.5,r-.5,float(p["height"]),float(p["lat"]),int(p["orbit"]),
                              int(p["cell"]),float(p["solar"] or "nan"),float(p["slope"] or "nan"),tile)
            found += 1
    if found != n or len(np.unique(records["orbit"])) != req["laser"]["orbits"]:
        raise ValueError("留出样本轨道或点数不符")
    return records


def metrics(data, orbit, alert=None):
    z = np.asarray(data, "f8")
    if not len(z):
        return None
    med = float(np.median(z))
    p90,p95 = np.percentile(abs(z),[90,95])
    return dict(n=len(z), orbits=len(np.unique(orbit)), bias=float(z.mean()), median=med,
                rmse=float(np.sqrt(np.mean(z*z))), mae=float(np.mean(abs(z))),
                nmad=float(np.median(np.abs(z-med))*1.4826), p90=float(p90), p95=float(p95),
                minimum=float(z.min()), maximum=float(z.max()),
                exceeded=int((abs(z)>alert).sum()) if alert is not None else None)


def map_products(grid, run, alert,external=False):
    specs = [("product","mean-height-residual","height_residual","m"),
             ("absolute","max-absolute-residual","absolute_residual","m"),
             ("samples","valid-spots","samples",""),("candidates","all-spots","candidates","")]
    if alert is not None:
        specs.append(("above","above-limit","above_count",""))
    files, layers = [], {}
    for role,stem,kind,unit in specs:
        path = stem+".tif"
        files.append([path,role])
        ds = tr.layer(path,grid,kind,run,gdal.GDT_Float32 if unit else gdal.GDT_UInt32,unit)
        ds.SetMetadataItem("RESIDUAL_DEFINITION", "DEM-EXTERNAL" if external else "DEM-LOLA")
        layers[role] = ds
    return files,layers


def sample(req,p):
    grid,opts = req["grid"],req["options"]
    if opts.get("external") and opts["diameter_m"] != 0:
        raise ValueError("外部检核仅支持点位取样，不能按激光光斑直径折算坡度")
    n = len(p)
    m = len(req["layers"])
    paths = req["files"]
    products = [tr.aligned(paths[layer["role"]],grid) for layer in req["layers"]]
    for ds in products:
        if ds.RasterCount != 1 or ds.GetRasterBand(1).GetUnitType() not in ("","m"):
            raise ValueError("高程检验只接受已核验的单波段米制 DEM")
    fill = tr.aligned(paths["fill"],grid) if "fill" in paths else None
    mask = geo.area_mask(grid)
    files,layers = map_products(grid,req["run_id"],opts["alert_m"],opts.get("external"))
    status = np.memmap("states.bin",mode="w+",dtype="u1",shape=(m,n))
    status[:] = 1
    errors = np.memmap("errors.bin",mode="w+",dtype="f8",shape=(m,n))
    errors[:] = np.nan
    support = np.full(n,255,dtype="u1")
    offsets = quadrature(opts["diameter_m"])
    scale = grid["resolution_m"]
    order = np.argsort(p["tile"],kind="stable")
    tiles,first,count = np.unique(p["tile"][order],return_index=True,return_counts=True)
    ranges = dict(zip(tiles,zip(first,count)))
    # Upper bound for all quadrature offsets, computed at the actual spots.
    sx,sy = scales(np.array([p["lat"].min(),p["lat"].max()]),grid)
    halo = math.ceil(max(float(sx.max()),float(sy.max()))*opts["diameter_m"]*.5/scale)+2
    if halo > 80:
        raise ValueError("光斑投影后的范围过大，请核对光斑直径和研究区投影")
    for i,((x,y,w,h),window,core) in enumerate(tr.tiles(grid,edge=TILE,margin=halo)):
        values = dict(product=np.zeros((h,w)),absolute=np.zeros((h,w)),samples=np.zeros((h,w),int),
                      candidates=np.zeros((h,w),int),above=np.zeros((h,w),int))
        if i in ranges:
            sample_area = mask.ReadAsArray(*window)>0
            area = sample_area[core]
            start,total = ranges[i]
            guard = fill.ReadAsArray(*window) if fill else None
            for layer_index,ds in enumerate(products):
                raw,valid = geo.pixels(ds,window)
                if (np.abs(raw[valid])>25000).any():
                    raise ValueError("检验高程超出 ±25 km，无法确认半径及高程单位")
                z = np.where(valid,raw,np.nan).astype(float)
                for pos in range(start,start+total,32768):
                    ids = order[pos:min(start+total,pos+32768)]
                    pts = p[ids]
                    xc,yc = pts["col"]-window[0],pts["row"]-window[1]
                    sx,sy = scales(pts["lat"],grid)
                    v,tag,prov = interpolate(z, guard if not layer_index else None, xc,yc,sx/scale,sy/scale,offsets,sample_area)
                    err = v - pts["height"]
                    errors[layer_index,ids] = err
                    status[layer_index,ids] = tag
                    if layer_index:
                        continue
                    support[ids] = prov
                    if opts.get("external"):
                        p["slope"][ids] = point_slopes(z,xc,yc,sx/scale,sy/scale)
                    else:
                        estimate = slopes(z,xc,yc,sx/scale,sy/scale)
                        p["slope"][ids] = np.where(np.isfinite(pts["slope"]),pts["slope"],estimate)
                    cols = np.floor(pts["col"]+.5).astype(int)-x
                    rows = np.floor(pts["row"]+.5).astype(int)-y
                    ok = np.isfinite(err)
                    if (ok & ~area[rows,cols]).any():
                        raise ValueError("有效 DEM 出现在研究区掩膜外，请核对范围")
                    np.add.at(values["candidates"],(rows,cols),1)
                    loc = (rows[ok],cols[ok])
                    np.add.at(values["samples"],loc,1)
                    np.add.at(values["product"],loc,err[ok])
                    np.maximum.at(values["absolute"],loc,abs(err[ok]))
                    if opts["alert_m"] is not None:
                        np.add.at(values["above"],loc,abs(err[ok])>opts["alert_m"])
        else:
            area = mask.ReadAsArray(x,y,w,h)>0
        values["product"] /= np.maximum(1,values["samples"])
        for role,ds in layers.items():
            observed = area if role in ("samples","candidates") else area & (values["samples"]>0)
            tr.write(ds,x,y,values[role],observed)
    for ds in layers.values():
        ds.FlushCache()
    del ds
    layers.clear()
    raster = tr.stats_for(files[0][0],grid,mask,False,allow_empty=True)
    if raster["valid_pixels"] and (pic:=geo.preview(tr.aligned(files[0][0],grid))):
        files.append(["preview.png","preview"])
        raster.update(preview=pic)
    return errors,status,support,files,raster


def summarize(req, p, errors, states, support):
    opts = req["options"]
    alert = opts["alert_m"]
    orbit = p["orbit"]
    reports = []
    good = states==0
    common = good.all(axis=0)
    for d,valid,reason,layer in zip(errors,good,states,req["layers"],strict=True):
        overlap = good[0] & valid
        record = dict(layer, count=len(p), valid=int(valid.sum()),
                      coverage=round(100*valid.mean(),5),
                      reasons={k:int((reason==i).sum()) for i,k in enumerate(STATUS)},
                      stats=metrics(d[valid],orbit[valid],alert),
                      all_common=metrics(d[common],orbit[common],alert),
                      paired=metrics(d[overlap],orbit[overlap],alert),
                      paired_final=metrics(errors[0,overlap],orbit[overlap],alert),
                      lost=int((valid&~good[0]).sum()), gained=int((~valid&good[0]).sum()))
        edge=dict(centre=int((reason==MASK_CENTRE).sum()),neighbour=int((reason==MASK_NEIGHBOUR).sum()))
        record["mask_edge"]=edge
        record["reasons"]["edge"]+=sum(edge.values())
        reports.append(record)
    valid = good[0]
    d = errors[0]
    steep = opts["steep_deg"]
    classes = {tag:support==i for i,tag in enumerate(FILL) if i<4 or np.any(support==i)}
    classes.update(steep=p["slope"]>=steep, gentle=p["slope"]<steep,
                   unknown_slope=~np.isfinite(p["slope"]), sunward=p["solar"]<90,
                   nightward=p["solar"]>=90, unknown_solar=~np.isfinite(p["solar"]))
    groups = {k:dict(count=int(sel.sum()),valid=int((valid&sel).sum()),stats=metrics(d[valid&sel],orbit[valid&sel],alert))
              for k,sel in classes.items()}
    cells = np.bincount(p["cell"], minlength=256)
    have = np.bincount(p["cell"][valid], minlength=256)
    square = np.bincount(p["cell"][valid], weights=d[valid]**2, minlength=256)
    rmse = np.sqrt(square/np.maximum(have,1))
    by_cell = [[i,int(cells[i]),int(have[i]),float(rmse[i]) if have[i] else None] for i in range(256)
               if cells[i] or i in req["laser"]["area"]]
    status = "not_evaluated" if not valid.any() else (
        "tuning" if opts["purpose"]=="tune" else "reused" if req["validation"]["repeated"] else
        "correlated" if req["validation"]["related"] else "held_out")
    extra={}
    if opts.get("external"):
        ref=req["laser"]
        if status=="held_out":
            status="external_samples" if ref["independent"] else "correlated"
        extra["external"]={k:ref[k] for k in ("outside","max_sigma_m","max_sigma_xy_m","independent","orbits")}
        # Estimate the contribution of reference uncertainty, assuming equal
        # independent horizontal axes. A missing slope cannot count as level.
        with open("spots.csv",newline="",encoding="utf8") as f:
            sigmas=np.array([(float(row["sigma_h_m"]),float(row["sigma_xy_m"])) for row in csv.DictReader(f)])
        measured=valid&np.isfinite(p["slope"])&(p["slope"]<90)
        unknown=int(np.count_nonzero(valid&~measured))
        estimated=np.hypot(sigmas[measured,0],sigmas[measured,1]*np.tan(np.deg2rad(p["slope"][measured].astype(float))))
        bound=float(estimated.max()) if estimated.size else None
        extra["external"].update(max_projected_sigma_m=bound,unknown_slope=unknown,
                                 slope_method="bilinear_max_gradient")
        target=req["validation"].get("target_m")
        eligible=(status=="external_samples" and target and not unknown and bound is not None
                  and bound<target and not math.isclose(bound,target,rel_tol=1e-12)
                  and ref["max_sigma_m"]<target)
        extra["meets_sample_target"]=bool(reports[0]["stats"]["rmse"]<=target) if eligible else None
    return dict(layers=reports,groups=groups,cells=by_cell,status=status,absolute="not_evaluated",**extra,
                coverage_cells=int((have>0).sum()),n_common=int(common.sum()),
                purpose=opts["purpose"],diameter_m=opts["diameter_m"],steep_deg=opts["steep_deg"],
                alert_m=alert,quadrature=len(quadrature(opts["diameter_m"])),**req["validation"])


def point_table(req, p, errors, states, support):
    with (open("spots.csv", newline="", encoding="utf8") as f,
          open("spot-residuals.csv","w",newline="",encoding="utf-8-sig") as out):
        rows = csv.reader(f)
        writer = csv.writer(out)
        columns = next(rows)
        external=req["options"].get("external")
        if external:
            columns[1:3]=["group_index","group"]
            columns=columns[:-2]
        extra = ["pixel_row_0","pixel_col_0","slope_used_deg","source","limit_exceeded"]
        if external:
            extra.extend(("sigma_xy_m","sigma_h_m"))
        for layer in req["layers"]:
            role = layer["role"]
            extra.extend([role+"_status",role+"_height_m",role+("_dem_minus_external_m" if external else "_dem_minus_lola_m")])
        writer.writerow(columns+extra)
        alert = req["options"]["alert_m"]
        for i,row in enumerate(rows):
            a = p[i]
            fields = [math.floor(a["row"]+.5),math.floor(a["col"]+.5),
                      float(a["slope"]) if np.isfinite(a["slope"]) else "",
                      FILL[support[i]] if not states[0,i] else "",
                      int(abs(errors[0,i])>alert) if not states[0,i] and alert is not None else ""]
            if external:
                fields.extend(row[-2:])
                row=row[:-2]
            for j,layer in enumerate(req["layers"]):
                reason = states[j,i]
                delta = float(errors[j,i])
                label="edge" if reason in (MASK_CENTRE,MASK_NEIGHBOUR) else STATUS[reason]
                fields.extend((label, "" if reason else float(a["height"]+delta), "" if reason else delta))
            writer.writerow(row+fields)


def tables(report):
    with open("height-statistics.csv","w",newline="",encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        keys = ("n","orbits","bias","rmse","mae","median","nmad","p90","p95","minimum","maximum","exceeded")
        writer.writerow(["layer","subset",*("groups" if k=="orbits" and report.get("external") else k for k in keys)])
        for layer in report["layers"]:
            for subset in ("stats","all_common","paired","paired_final"):
                writer.writerow([layer["role"],subset,*[(layer[subset] or {}).get(k) for k in keys]])
        for role,group in report["groups"].items():
            writer.writerow(["product",role,*[(group["stats"] or {}).get(k) for k in keys]])
    with open("height-support.csv","w",newline="",encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(["cell","available","valid","rmse_m"])
        writer.writerows(report["cells"])


def evaluate(req):
    p = load(req)
    errors,states,support,files,raster = sample(req,p)
    report = summarize(req,p,errors,states,support)
    point_table(req,p,errors,states,support)
    tables(report)
    files.extend([["spot-residuals.csv","spots"],["height-statistics.csv","statistics"],
                  ["height-support.csv","support"]])
    return dict(files=files,validation=report,raster=raster,unit="m")


if __name__ == "__main__":
    gdal.UseExceptions()
    req = json.loads(Path("request.json").read_text(encoding="utf8"))
    result = evaluate(req)
    Path("result.json").write_text(json.dumps(result,ensure_ascii=False,allow_nan=False), encoding="utf8")

