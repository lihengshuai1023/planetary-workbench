"""Portable contracts for the three fixed raster kernels in the compute queue."""
from pathlib import Path
import re

from .node_stream import require, hash_file, stamp

# v4 adds verified upload prefixes only for newly approved, opt-in jobs.
# Both sides always enforce limits on the expanded catalogue.
PROTOCOL = 4
MOSAICS = {"mosaic":"declared_ortho","dom":"reference_dem","stereo_dom":"stereo_dem"}
KERNELS = {"mosaic": ("mosaic", "production_raster.py", "正射影像镶嵌"),
           "dom": ("mosaic", "production_raster.py", "参考地形正射后的最终镶嵌"),
           "stereo_dom": ("mosaic", "production_raster.py", "立体正射后的最终镶嵌"),
           "dom_fusion": ("dom_fusion", "dom_render.py", "DOM 分源择优及显示融合"),
           "terrain_fusion": ("dem", "terrain_raster.py", "已质检地形融合")}
REVIEW = ("product", "quality", "sigma", "angle", "accepted", "risks")
SERIES = ("shadowcam-radiance", "nac-iof", "nac-radiance")
CODE = ("node_stream", "node_contract", "compute_node", "node_validate", "node_retry",
        "command_jobs", "dom_fusion", "terrain_fusion",
        "production_raster", "coverage_metrics", "terrain_raster", "terrain_merge",
        "terrain_model", "terrain_weighting", "dom_render", "dom_model", "dom_transition", "dom_profiles", "dom_seam_tone", "dom_pairs", "dom_review", "rework_raster")
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def review_roles(options):
    return REVIEW+(("mean-ray","mean-lr","scatter") if options.get("weighting") else ())


def algorithm():
    return stamp({s: hash_file(Path(__file__).with_name(s+".py")) for s in CODE})


def available(plan):
    mode = plan["options"]["mode"]
    if mode not in KERNELS or any(key in plan or key in plan["options"]
                                   for key in ("refresh","rework","rematch")):
        return None
    if plan["steps"][-1]["kind"] != KERNELS[mode][0]:
        return None
    return KERNELS[mode][2]


def trusted_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value)


def pick(mapping, names):
    return {key:mapping[key] for key in names.split()}


def input_name(index):
    return f"input-{index:04d}.tif"


def safe_request(mode, req):
    """Return the exact input names in transmission order. Never accept a pathname."""
    require(mode in KERNELS and req["kind"] == KERNELS[mode][0])
    require(re.fullmatch("[0-9a-f]{32}",req["run_id"]))
    grid=req["grid"]
    require(all(type(grid[k]) is int and 0 < grid[k] <= 1_000_000 for k in ("width","height"))
            and grid["width"]*grid["height"] <= 2_000_000_000
            and grid["radius_m"] == 1737400 and grid["resolution_m"] > 0
            and isinstance(grid["wkt"],str) and "moon" in grid["wkt"].lower()
            and len(grid["wkt"]) < 65536 and len(grid["extent"]) == 4
            and grid["mask"].get("type") == "MultiPolygon", "月球格网、研究区或坐标基准不符合节点要求")
    common={"kind","run_id","grid"}
    if "support_goal" in req:
        goal=req["support_goal"]
        require(isinstance(goal,dict) and set(goal)=={"repeat","basis"}
                and type(goal["repeat"]) is int and 2<=goal["repeat"]<=8
                and goal["basis"] in (("pairs","disjoint") if mode=="terrain_fusion" else ("observations",)))
        common.add("support_goal")
    names=[]
    if mode in MOSAICS:
        require(set(req)==common|{"sources","surface","blend","unit"}
                and req["blend"] in ("first","mean") and req["surface"]==MOSAICS[mode]
                and trusted_id(req["unit"]) and isinstance(req["sources"],list) and 1<=len(req["sources"])<=240)
        names.extend(req["sources"])
    else:
        opts=req["options"]
        require(opts["mode"]==mode and re.fullmatch("[0-9a-f]{32}",opts["parent_id"]))
        if mode=="dom_fusion":
            from .dom_fusion import settings
            require(set(req)==common|{"scenes","options"} and settings(opts)==opts)
            require(opts["ortho_ids"]==[s["step"] for s in req["scenes"]])
            for s in req["scenes"]:
                require(s["series"] in SERIES and s["sensor"]+"-"+s["unit"]==s["series"]
                        and trusted_id(s["product"]) and trusted_id(s["observation"])
                        and (set(s["files"])=={"product","support","illumination"} if opts.get("sun_guided")
                             else set(s["files"]) in ({"product"},{"product","support"})))
                names.append(s["files"]["product"])
                if "support" in s["files"]:
                    names.append(s["files"]["support"])
                if opts.get("sun_guided"):
                    names.append(s["files"]["illumination"])
        else:
            from .terrain_fusion import settings
            require(not opts.get("point_fusion"),"逐点联合需要本机点表，不能作为纯栅格任务下发")
            fields=common|{"groups","options","reference"}
            if opts.get("weighting"):
                fields.add("nac_prior")
                prior=req.get("nac_prior")
                require(type(prior) in (float,int) and .01<=prior<=.99 and
                        (opts["weighting"]=="tune" or prior==.5)
                        and {g["sensor"] for g in req["groups"]}=={"nac","shadowcam"})
            require(set(req)==fields and settings(opts)==opts)
            require(opts["pair_ids"]==[g["id"] for g in req["groups"]])
            for g in req["groups"]:
                require(g["sensor"] in ("nac","shadowcam") and set(g["files"])==set(review_roles(opts))
                        and len(g["observations"])==2 and all(trusted_id(x) for x in g["observations"])
                        and len(set(g["observations"]))==2 and type(g["number"]) is int
                        and type(g["pixels"]) is int and g["pixels"]>=0)
                names.extend(g["files"][role] for role in review_roles(opts))
            if opts["use_lola"]:
                names.append(req["reference"])
            else:
                require(req["reference"] is None)
    require(names==[input_name(i) for i in range(len(names))], "仅允许传输本次确认的栅格副本")
    return names


def limit(mode, req):
    """Allow for TIFF compression overhead, weight bands, QA and small sidecars."""
    pixels=req["grid"]["width"]*req["grid"]["height"]
    if mode in MOSAICS:
        mode="mosaic"
    bands={"mosaic":2, "dom_fusion":20+3*int(bool(req.get("options",{}).get("source_review")))+int(bool(req.get("options",{}).get("sun_guided")))+3*int(bool(req.get("options",{}).get("transition")))+2*int(bool(req.get("options",{}).get("halo_guard")))+int(bool(req.get("options",{}).get("seam_tone")))+5*int(bool(req.get("options",{}).get("seam_pairs")))+len(req.get("scenes",()))*3,
           "terrain_fusion":17+len(req.get("groups",()))+(5 if req.get("options",{}).get("weighting") else 0)}[mode]
    if mode == "mosaic":
        bands += (len(req.get("sources",req.get("images",())))+14)//15
    return min(64*1024**3, 64*1024**2+pixels*6*bands)


def record_name(mode):
    return "validated.json" if mode in MOSAICS else "result.json"


def expected(mode, req, preview):
    """Both ends compute the name and role table without consulting result paths."""
    if mode in MOSAICS:
        outputs={"product":"product.tif","count":"count.tif","contributors":"contributors.tif"}
    elif mode=="dom_fusion":
        outputs=dict(product="display.tif",baseline="before-blend.tif",source="source.tif",
                     count="count.tif",observations="usable-observations.tif",eligible="usable-source.tif",
                     fallback="fallback.tif",risk="risk.tif",registration="relative-registration.tif",
                     support="terrain-flags.tif",quality="quality.tif",registration_table="registration.csv",
                     source_table="sources.csv",weights="weights.tif",registration_grid="registration-grid.csv")
        if req.get("options",{}).get("blend")=="adaptive":
            outputs.update(coarse="coarse-display.tif",coarse_source="coarse-source.tif")
        if req.get("options",{}).get("transition"):
            outputs.update(unadjusted="before-transition.tif",tone_shift="display-offset.tif",
                           tone_guard="display-protection.tif")
            if req["options"].get("halo_guard"):
                outputs.update(tone_initial="display-initial.tif",tone_review="display-review.tif")
            if req["options"].get("seam_tone"):
                outputs["tone_review"]="display-review.tif"
        if req.get("options",{}).get("seam_pairs"):
            outputs.update(partner="seam-partner.tif",seam_code="seam-check.tif",seam_shift="seam-shift.tif",
                           seam_gradient="seam-gradient.tif",all_views="all-views.tif")
        if req.get("options",{}).get("sun_guided"):
            outputs["illumination"]="selected-illumination.tif"
        if req.get("options",{}).get("source_review"):
            outputs.update(source_review="source-review.tif",source_signal="source-signal.tif",
                           alternative_source="alternative-source.tif")
        for group in sorted({s["series"] for s in req["scenes"]}):
            require(group in SERIES)
            outputs[group]=group+".tif"
            outputs[group+"_source"]=group+"-source.tif"
    else:
        outputs=dict(product="final-DEM.tif",source="final-source.tif",fill="fill-mask.tif",
                     stereo="stereo-DEM.tif",angle="intersection-angle.tif",sigma="model-sigma.tif",
                     spread="height-range.tif",valid_pairs="pair-count.tif",observations="observation-count.tif",
                     disjoint="disjoint-count.tif",possible="candidate-count.tif",points="support-points.tif",
                     support="stereo-source.tif",risks="fusion-risks.tif",weights="pair-weights.tif")
        sensors=sorted({g["sensor"] for g in req["groups"]})
        for sensor in sensors:
            require(sensor in ("nac","shadowcam"))
            outputs[sensor]=sensor+"-DEM.tif"
        if len(sensors)>1:
            outputs["difference"]="NAC-minus-ShadowCam.tif"
        if req.get("options",{}).get("weighting"):
            outputs.update(candidate="conflict-candidate.tif",decision="weight-decision.tif",
                           nac_reason="NAC-evidence.tif",shadowcam_reason="ShadowCam-evidence.tif",
                           nac_share="NAC-contribution.tif")
    if preview:
        outputs["preview"]="preview.png"
    return outputs


def results(mode, req, record):
    stats=record if mode in MOSAICS else record["raster"]
    require(isinstance(stats,dict) and type(stats["valid_pixels"]) is int
            and (stats["width"],stats["height"])==(req["grid"]["width"],req["grid"]["height"])
            and 0<=stats["valid_pixels"]<=stats["area_pixels"]<=stats["width"]*stats["height"])
    allowed=expected(mode,req,bool(stats.get("preview")))
    if mode not in MOSAICS:
        items=record["files"]
        require(isinstance(items,list) and len(items)==len(allowed)
                and {role:name for name,role in items}==allowed, "回传的图层、文件名或用途不完整")
    if mode=="terrain_fusion":
        require(record["height_reference"]=="sphere_1737400" and record["unit"]=="m")
    if mode=="dom_fusion":
        require(record["unit"]=="display")
    return allowed

