"""离线 WebKit 集成测试。分别检查极区有效区叠加及本地和待下载影像混合选片。"""
import argparse
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from desktop_pair_selection import prepare
from test_effective_selection import examples, nac, search, catalog, REGION
from planetary_workbench import coverage_grid as cg, effective_coverage as ec
from planetary_workbench.search_spatial import preview_outline
from planetary_workbench.stereo_pairs import search_rows


def footprint_keys(svc, tid):
    sid = svc.searches.history(tid)[0]["id"]
    return {ec.scene_id(row["product_id"]): cg.fingerprint(preview_outline(row, estimates=False))
            for row in search_rows(svc, tid, sid, False)}


def masks(svc, tid, scenes, *, scene_rates=None):
    import numpy as np
    grid = cg.Grid(svc.store.get_task(tid)["region"])
    keys = footprint_keys(svc, tid)
    y, x = np.mgrid[:grid.h,:grid.w]
    for i, s in enumerate(scenes):
        valid = (x >= grid.w//4) if i else (x < (grid.w+1)*3//4)
        b = cg.pack(valid) & grid.inside
        png = cg.png(np.uint8(np.where(valid, (np.hypot(x, y)*3)%255, 0)))
        meta = dict(status="estimated", registered=True, source="测试影像", source_m=2,
                    texture=grid.percent(b), scene_footprint_key=keys[s])
        if scene_rates is not None:
            meta.update(rate(scene_rates[i]))
        ec.save(svc.searches, tid, grid, s, meta, b, png, dict(signal=b, texture=b))


def rate(n):
    return dict(scene_rate=n, scene_rate_info=dict(
        source="测试整景栅格", method="overview", source_m=12, sample_m=24, estimated=True,
        area_m2=57600, valid_area_m2=n*576 if n is not None else None,
        valid_cells=n, total_cells=100, reason="只有局部裁片" if n is None else ""))


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    svc = WorkbenchService(root / "state")
    svc.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    fixture = prepare(svc, root / "本地影像")
    masks(svc, fixture["task"], ["M016000000S","M016000001S"], scene_rates=[80, 90])
    # 第 51 景整景成像率最高，研究区有效覆盖为零。另设局部裁片和整景为零的对照。
    grid = cg.Grid(svc.store.get_task(fixture["task"])["region"])
    keys = footprint_keys(svc, fixture["task"])
    for i, n in enumerate([None, 0, 98], 48):
        scene = f"M{16000000 + i:09d}S"
        ec.save(svc.searches, fixture["task"], grid, scene,
                dict(status="estimated", scene_footprint_key=keys[scene], **rate(n)), 0)
    tid = svc.store.create_task({"name":"本地复用验收"})["id"]
    fixture["reuse"] = tid
    svc.store.update_task(tid, {"revision":1, "task":{"name":"本地复用验收"}, "region":REGION})
    rows = list(examples())
    search(svc, tid, rows)
    masks(svc, tid, [r["identifier"][:-1] for r in rows], scene_rates=[88, 90])
    local = nac(root / (rows[0]["identifier"]+".IMG"), product=rows[0]["identifier"])
    svc.catalog.import_path(tid, str(local))

    other = svc.store.create_task({"name":"备用像对验收"})["id"]
    fixture["spares"] = other
    svc.store.update_task(other, {"revision":1, "task":{"name":"备用像对验收"}, "region":REGION})
    more = list(examples(4))
    search(svc, other, more)
    masks(svc, other, [r["identifier"][:-1] for r in more])
    check_task=svc.store.create_task({"name":"分批核验"})["id"]
    fixture["adaptive"]=check_task
    svc.store.update_task(check_task, {"revision":1,"task":{"name":"分批核验"},"region":REGION})
    search(svc,check_task,list(examples(12)))
    refine=svc.store.create_task({"name":"质量择优"})["id"]
    fixture["refine"]=refine
    svc.store.update_task(refine, {"revision":1,"task":{"name":"质量择优"},"region":REGION})
    search(svc,refine,list(examples(16)))
    def check_mask(grid,row,local,prefix,poll,local_only):
        if analyze.call_count==10:
            for _ in range(300):
                poll()
                time.sleep(.015)
            raise AssertionError("未在第二景暂停")
        return dict(status="estimated",source="离线核验",coverage=100,quality=.75),grid.inside,None,dict(
            texture=grid.inside,signal=grid.inside)
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("选片操作不应下载瓦片、文件或启动生产")
    with (
        patch.object(Gtk.Window,"set_default_size", lambda win,w,h: size(win,args.width,args.height)),
        patch("planetary_workbench.download_manifest.discover", side_effect=catalog) as products,
        patch("planetary_workbench.effective_coverage.analyze", side_effect=check_mask) as analyze,
        patch.object(svc.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(svc.transfers,"start",side_effect=forbidden) as jobs,
        patch.object(svc.production,"start",side_effect=forbidden) as production,
    ):
        result = run_window(svc, fixture, capture, script_name="desktop_effective.js",
                            checkpoint="gap-sites")
        assert analyze.call_count==22 and len({call.args[1]["id"] for call in analyze.call_args_list[:10]})==10
        assert len({call.args[1]["id"] for call in analyze.call_args_list[10:]})==12
        assert len(ec.read(svc.searches,refine,cg.Grid(svc.store.get_task(refine)["region"]).key))==12
        assert len(ec.read(svc.searches,check_task,cg.Grid(svc.store.get_task(check_task)["region"]).key))==9
        tiles.assert_not_called()
        jobs.assert_not_called()
        production.assert_not_called()
        requested=[v.args[0]["product_id"] for v in products.call_args_list]
        assert requested[0]==rows[1]["identifier"] and len(requested)==1+result["standbys"],requested
        assert len(set(requested[1:]))==result["standbys"]
        assert rows[0]["identifier"] not in requested[1:]
    assert not failed, failed
    print("有效区与本地复用 WebKit 回归通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-effective-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), parser.parse_args())

