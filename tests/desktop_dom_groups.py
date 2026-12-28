"""Two synthetic, co-registered strips, each called ortho-1 in its own history.

Only the upstream histories are constructed. The picker, controller, plan,
worker, result files and reopen path use the normal workbench implementations.
"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from desktop_archive import run_window
from test_production_rasters import PREFIX, REGION, wait_for
from planetary_workbench import dom_groups, production, production_derived as derived
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService


def sources(root):
    import numpy as np
    from osgeo import gdal
    from planetary_workbench.production_raster import make_tiff

    gdal.UseExceptions()
    service=WorkbenchService(root/"library")
    service.dependencies.configure({"prefix":str(PREFIX),"isisdata":None})
    service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    tid=service.store.create_task(dict(name="跨组 DOM"))["id"]
    task=service.store.update_task(tid,dict(revision=1,task=dict(name="跨组 DOM"),region=REGION))
    grid=make_grid(task["region"],5)
    y,x=np.indices((grid["height"],grid["width"]))
    values=np.sin(.31*x)+np.cos(.17*y)+np.sin(.053*x*y)
    base=service.production._task_folder(tid,True)

    def publish(rid,mode,image=None):
        stamp="2026-01-01T00:00:0"+rid[0]+"Z"
        step="ortho-1" if image else "merged"
        kind="ortho" if image else "dem"
        path=base/rid
        folder=path/"results"/step
        folder.mkdir(parents=True)
        target=folder/"product.tif"
        ds=make_tiff(str(target),grid)
        ds.SetMetadata(dict(WORKBENCH_RUN=rid,WORKBENCH_PRODUCT=kind,
                            PIXEL_VALUES=image["unit"] if image else "m",
                            SOURCE_PRODUCT_ID=image["product_id"] if image else "test"))
        if not image:
            ds.SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
            ds.GetRasterBand(1).SetUnitType("m")
        ds.GetRasterBand(1).WriteArray((values if rid[0]=="1" else 10+values*2).astype("f4"))
        ds=None
        stat=target.stat()
        product=dict(name=target.name,role="product",attrs=attrs(stat),size=stat.st_size,
                     sha256=production.digest(target))
        spec=dict(id=step,kind=kind,label=step,index=0 if image else None,dependencies=[],tools=[])
        snap=dict(task_id=tid,revision=task["revision"],region=task["region"],title=mode,
                  grids=dict(output=grid),images=[image] if image else [],steps=[spec],
                  options=dict(mode=mode),warnings=[])
        result=dict(raster=dict(valid_pixels=values.size,area_pixels=values.size,coverage_percent=100,
                                width=grid["width"],height=grid["height"],resolution_m=5))
        if image:
            binding=dict(id=rid,run_id=rid,version=rid,solution_sha256=rid*2)
            snap.update(upstream=dem,camera_solution=dict(binding=binding))
            snap["options"].update(surface="product",parent_id=dem["id"],image_ids=[image["id"]])
            result.update(terrain_sha256=dem["files"][0]["sha256"],surface="final_dem",
                          unit=image["unit"],camera_binding=binding)
        rec=dict(spec,plan_hash=fingerprint(snap),files=[product],result=result,commands=[],
                 parents={},inputs={},started_at=stamp,finished_at=stamp)
        state=dict(id=rid,task_id=tid,revision=task["revision"],title=mode,created_at=stamp,updated_at=stamp,
                   status="succeeded",input_hashes={},count=1,completed=[rec],hash=rec["plan_hash"],attempt=1)
        atomic_json(folder/"step.json",rec)
        atomic_json(path/"snapshot.json",snap)
        atomic_json(path/"state.json",state)
        assert not production.invalid_steps(path,state,snap)
        return derived.freeze_parent(path,state,[rec],[derived.registered(path,rec,"product")])

    dem=publish("3"*32,"terrain_fusion")
    for i,sensor,instrument,unit in (("1","nac","NACL","iof"),("2","shadowcam","SHADOWCAM","radiance")):
        path=root/(i+".cub")
        path.write_bytes(b"fixture only")
        raw=dict(id=i,path=str(path),name=path.name,attrs=attrs(path.stat()),size=path.stat().st_size)
        image=dict(raw,original=raw,product_id="test"+i,sensor=sensor,instrument=instrument,unit=unit,observation=i)
        publish(i*32,"final_ortho",image)
    return service,tid


def check_delivery(destination,service,fixture):
    def query(action,**body):
        return service.results.request(fixture["task"],fixture["output"],action,body)
    main=dict(version=query("layers")["version"],layer="display/product")
    items=query("source_window",**main,window=[25,25,20,20])["items"]
    assert [r["step"] for r in items]==["ortho-1",fixture["second"]+":ortho-1"]
    assert all(r["available"]==400 for r in items)
    setup=query("delivery_setup",**main)
    groups=[dict(run=g["run"],version=g["version"],layers=[x["id"] for x in g["items"]])
            for g in setup["runs"]]
    dem="3"*32
    assert [g["run"] for g in groups].count(dem)==1
    destination.mkdir()
    plan=dict(**main,groups=groups,directory=str(destination),options=dict(pdf=False,gpkg=False))
    signature=query("delivery_plan",**plan)["hash"]
    query("delivery_start",hash=signature,plan=plan)
    deadline=time.monotonic()+30
    result=query("delivery_status")
    while result["status"]=="running" and time.monotonic()<deadline:
        time.sleep(.05)
        result=query("delivery_status")
    assert result["status"]=="succeeded",result["activity"]
    report=json.loads((Path(result["path"])/"report.json").read_text("utf-8"))
    assert str(destination.parent) not in json.dumps(report,ensure_ascii=False)
    assert sum(r["run"]==dem for r in report["files"])==1
    versions=report["executions"]
    assert len(versions)==4 and {v["id"] for v in versions}=={g["run"] for g in groups}
    display=next(v for v in versions if v["id"]==fixture["output"])
    assert [v["id"] for v in display["ortho_bindings"]]==[fixture["first"],fixture["second"]]
    assert [(s["source_run"],s["source_step"],s["camera_id"]) for s in display["ortho_sources"]]==[
        (fixture[key],"ortho-1",fixture[key]) for key in ("first","second")]


def check(root):
    service,tid=sources(root)
    try:
        first="1"*32
        extra,=dom_groups.catalog(service,tid,first)
        assert extra["id"]=="2"*32
        opts=dict(mode="dom_fusion",parent_id=first,ortho_runs=[dict(id=extra["id"],hash=extra["hash"])],
                  ortho_ids=["ortho-1",extra["id"]+":ortho-1"],blend="best",
                  rules=[dict(action="lock",step=extra["id"]+":ortho-1",vertices=[[.1,.1],[.2,.1],[.2,.2]])])
        plan=service.production.plan(tid,opts)
        assert plan["runnable"],plan["blockers"]
        start=service.production.start(tid,dict(options=opts,hash=plan["hash"]))
        done=wait_for(service.production,tid,start["id"],timeout=30)
        assert done["status"]=="succeeded",done.get("error")
        assert not done["invalid_steps"]
        assert [s["source_run"] for s in done["snapshot"]["scenes"]]==[first,extra["id"]]
        fixture=dict(task=tid,first=first,second=extra["id"],output=start["id"])
        check_delivery(root/"跨组 交付",service,fixture)
        print("跨组正射选择、融合和重开",run_window(service,fixture,script_name="desktop_dom_groups.js"))
    finally:
        service.results.close()
        service.downloads.close()


if __name__=="__main__":
    if not PREFIX:
        raise SystemExit("请设置 PLANETARY_TEST_GDAL_PREFIX")
    with TemporaryDirectory(prefix="lunar-ortho-") as folder,patch.dict(
            os.environ,HOME=folder,WORKBENCH_RENDERER="software",ISISDATA=""):
        check(Path(folder))
