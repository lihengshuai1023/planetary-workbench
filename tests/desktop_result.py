"""Read-only result viewer WebKit replay on an isolated lunar test application."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService,run_window


def main():
    import gi
    from desktop_appearance import snapshots
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch",type=Path)
    parser.add_argument("--fixture",dest="name",default=None)
    parser.add_argument("--step")
    parser.add_argument("--spots",help="另一份同冻结点集、同用途的调参或对照检验记录")
    parser.add_argument("--seams",help="同格网显示图的对照版本")
    parser.add_argument("--capture",type=Path)
    parser.add_argument("--width",type=int,default=1280)
    parser.add_argument("--height",type=int,default=860)
    parser.add_argument("--dark",action="store_true")
    parser.add_argument("--software",action="store_true",help="检查无 WebGL 时的深度缓冲绘制")
    parser.add_argument("--switch-to",help="同任务的另一版成果，用于复查切层、关窗和交付重查（不导出）")
    parser.add_argument("--downstream",help="预演指定旧版的关联更新与整幅切换")
    parser.add_argument("--rematch",action="store_true")
    parser.add_argument("--sites",choices=("cross","seam","registration","nac","shadowcam","weak"),
                        help="locate a review window and open a local repair without starting production")
    parser.add_argument("--planar",action="store_true",help="在临时库检验模拟偏移及两图独立量测")
    parser.add_argument("--delivery",action="store_true",help="在新建的临时目录中检查报告导出和取消")
    parser.add_argument("--start-rework",action="store_true",help="只在工程临时实验库生成新版本")
    args=parser.parse_args()
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要本机图形会话")
    root=args.scratch.resolve()
    if args.name:
        link=json.loads((root/(args.name+".json")).read_text())
        task,rid=link["task"],link["id"]
        base=root/"app"
    else:
        base=root
        runs=[s.parent for s in root.glob("production/*/*/state.json")
              if json.loads(s.read_text())["status"]=="succeeded"]
        task,rid=runs[0].parent.name,runs[0].name
    app=WorkbenchService(base)
    info=app.results.request(task,rid,"layers",{})
    primary=next((x for x in info["layers"] if x["role"]=="product"
                  and (not args.step or x["id"]==args.step+"/product")),None)
    if not primary:
        issues=app.production.detail(task,rid).get("invalid_steps") or {}
        reason=issues.get(args.step) or next(iter(issues.values()),"请核对验收库、步骤名和成果类型")
        raise RuntimeError(f"{args.name or rid} 未找到可用的主成果图层（{args.step or '默认步骤'}）· {reason}")
    step=primary["step"]
    if args.start_rework and (not root.is_relative_to((Path(__file__).parents[1]/"tmp/v025-check").resolve())
                              or step not in ("display","merged")):
        raise ValueError("请选择临时验收库中的融合版本")
    fixture=dict(task=task,run=rid,step=step,kind=primary["type"],mode=info["mode"],
                 rematch=args.rematch,sites=args.sites,software=args.software,rework=step in ("display","merged"),start_rework=args.start_rework)
    if args.spots:
        other=json.loads((root/(args.spots+".json")).read_text())
        if other["task"]!=task or other["id"]==rid:
            raise ValueError("请选择同任务的另一份高程检验")
        a,b=[app.production.detail(task,key)["snapshot"] for key in (rid,other["id"])]
        assert all(check["options"]["purpose"]=="tune" for check in (a,b))
        only=[check["laser"].get("comparison_only",False) for check in (a,b)]
        assert only[0] is only[1] and isinstance(only[0],bool)
        fixture.update(spots=other["id"],comparisonOnly=only[0])
    if args.switch_to:
        other=json.loads((root/(args.switch_to+".json")).read_text())
        if other["task"]!=task or other["id"]==rid or args.delivery or args.start_rework:
            parser.error("切换复查需要同任务另一版成果，不能与导出或返工同时使用")
        fixture["switchTo"]=other["id"]
    if args.seams:
        fixture["seams"]=json.loads((root/(args.seams+".json")).read_text())["id"]
    if args.planar:
        if not root.is_relative_to((Path(__file__).parents[1]/"tmp/v025-check").resolve()):
            raise ValueError("模拟点只允许存入临时库")
        from pyproj import Proj
        g=info["grids"][primary["grid"]]
        proj=Proj(g["proj"])
        fixture["planar"]="id,lon_deg,lat_deg,sigma_xy_m,column,row,light\n"
        for i,(u,v) in enumerate([(0.52,0.53),(0.28,0.45),(0.67,0.39),(0.73,0.61),(0.46,0.59),(0.53,0.79)]):
            c,r=int(g["width"]*u),int(g["height"]*v)
            lon,lat=proj(g["extent"][0]+(c+.5)*g["resolution_m"]-3,
                         g["extent"][3]-(r+.5)*g["resolution_m"]-4,inverse=True)
            fixture["planar"]+=f"SIM{i+1},{lon},{lat},1,{c},{r},unknown\n"
    if args.downstream:
        fixture["previous"]=json.loads((root/(args.downstream+".json")).read_text())["id"]
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    with (tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        if args.delivery:
            work=Path(temp)/"中文 交付"
            work.mkdir()
            fixture["delivery"]=str(work)
        print(run_window(app,fixture,capture,script_name="desktop_result.js",timeout=160))
        if args.delivery:
            assert len(list(work.iterdir()))==1
            assert len(list(work.glob("Moon-*/report.pdf")))==1
            if args.planar:
                assert len(list(work.glob("Moon-*/quality/planar-points.csv")))==1
    assert not failed,failed


if __name__=="__main__":
    main()
