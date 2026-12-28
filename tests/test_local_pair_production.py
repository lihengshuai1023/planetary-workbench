"""Local stereo batches: frozen labels, per-pair adjustment and isolated recovery."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import compute_chain, production, production_pairs, production_plan, terrain_fusion
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_worker import STAGES, Worker
from planetary_workbench.service import WorkbenchService
from test_production import BOUNDS, shadow
from test_production_pairs import image


def local(**changes):
    raw=dict(mode="dem",pair_mode="local",resolution_m=5,auto_margin=256,image_ids=list("abc"),
             pairs=[dict(left="c",right="b"),dict(left="a",right="b")])
    return production_plan.options(raw | changes)


class LocalPlans(unittest.TestCase):
    def test_camera_only_run_pins_pairs_without_scheduling_stereo(self):
        from test_processed_pairs import cube
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = WorkbenchService(root / "db")
        self.addCleanup(service.downloads.close)
        tid = service.store.create_task({"name": "相机准备"})["id"]
        ids, stamps = [], []
        for i, stage in enumerate(("raw", "calibrated", "camera")):
            path = cube(root / f"{i}.cub", i, stage)
            service.catalog.import_path(tid, str(path), imported_ids=ids)
            stamps.append([ids[-1], path.stat().st_size, str(path.stat().st_mtime_ns)])
        a, b, c = ids
        links = dict(inputs=stamps, pairs=[dict(left=b, right=a, method="asp_mgm"),
                      dict(left=b, right=c, backup_for=0, backup_below=75)], backup_limits=dict(min_direct=50))
        params = dict(mode="camera", image_ids=ids, confirm_calibrated=True, camera_pairs=links)
        report = dict(selected_prefix=str(root / "none"), auxiliary=[])
        def plan(**changes):
            opts = production_plan.options(params | changes)
            self.assertEqual(opts, production_plan.options(opts))
            return production_plan.make_plan(service.catalog, report, tid, opts)["snapshot"]
        snap = plan()
        self.assertEqual(snap["options"]["camera_pairs"], links)
        self.assertEqual([s["kind"] for s in snap["steps"]], ["calibrate", "camera", "camera", "camera"])
        self.assertEqual([s["index"] for s in snap["steps"] if s["kind"] == "camera"], [0, 1, 2])
        self.assertNotIn("pairs", snap["options"])
        for changes in (dict(mode="calibrate"), dict(image_ids=ids[::-1]),
                        dict(camera_pairs=dict(links, pairs=links["pairs"][::-1]))):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                plan(**changes)
        stamps[0][2] = str(int(stamps[0][2]) + 1)
        with self.assertRaises(ValidationError):
            plan()

    def test_only_explicit_local_can_skip_binding(self):
        opts=local()
        self.assertEqual(opts,production_plan.options(opts))
        with self.assertRaisesRegex(ValidationError,"相机版本"):
            production_plan.options({k:v for k,v in opts.items() if k!="pair_mode"})
        one=opts["pairs"][0]
        self.assertEqual(len(local(image_ids=["b","c"],pairs=[one])["pairs"]),1)
        binding=dict(id="1"*32,run_id="2"*32,version="3"*32,solution_sha256="4"*64)
        for case in (dict(camera_solution=binding),dict(camera_review="5"*32),dict(selection_version=1),
                     dict(camera_change={}),dict(pair_mode="other"),dict(auto_margin=None),
                     dict(pairs=[one]),dict(pairs=opts["pairs"]+[dict(left="b",right="c")]),
                     dict(mode="stereo_dom",dem_resolution_m=10),dict(trial=dict(methods=["asp_bm"])),
                     dict(image_ids=[str(i) for i in range(65)]),dict(pairs=[one]*129)):
            with self.subTest(case=case),self.assertRaises(ValidationError):
                local(**case)

    def test_label_guards_and_shared_settings(self):
        opts=local()
        a,b,c=[image(k) for k in "abc"]
        for bad in (dict(c,sensor="shadowcam"),dict(c,observation="b"),dict(c,start=b["start"])):
            with self.assertRaises(ValidationError):
                production_plan.processing_steps(opts,[a,b,bad])
        with self.assertRaisesRegex(ValidationError,"多个版本"):
            production_plan.processing_steps(opts,[dict(a,product_id="M117027072LE"),b,
                                                    dict(c,product_id="M117027072LC")])
        rows=[dict(a,level="edr",attached_camera=False),b,dict(c,level="cdr",attached_camera=False)]
        steps=production_plan.processing_steps(opts,rows)
        self.assertEqual([s["id"] for s in steps[:5]],
                         ["calibrate-01","camera-01","camera-02","cdr-03","camera-03"])
        self.assertEqual(steps[2]["uses"],2)
        self.assertNotIn("spiceinit",steps[2]["tools"])
        self.assertEqual(steps[5]["dependencies"],["camera-03","camera-02"])
        self.assertEqual(steps[7]["dependencies"],["camera-01","camera-02"])

    def test_trial_keeps_full_selection_but_only_prepares_needed_cameras(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            service=WorkbenchService(root/"db")
            tid=service.store.create_task({"name":"small"})["id"]
            service.store.update_task(tid,dict(task=dict(name="small"),revision=1,bounds=BOUNDS))
            ids=[]
            for i in range(3):
                path=shadow(root/f"{i}.cub",f"M01314280{i}SE",raw=i==0)
                data=path.read_bytes().replace(b"2023-01-04",f"2023-01-0{i+1}".encode())
                if i==2:
                    tables="".join(f"Object = Table\nName = {k}\nEnd_Object\n" for k in
                                   ("InstrumentPointing","InstrumentPosition","BodyRotation","SunPosition"))
                    label=data[:4096].rstrip().removesuffix(b"End")+tables.encode()+b"End\n"
                    data=label.ljust(4096,b" ")+data[4096:]
                path.write_bytes(data)
                service.catalog.import_path(tid,str(path))
                ids.append(next(p["id"] for p in service.catalog.references(tid) if p["path"]==str(path)))
            a,b,c=ids
            config=dict(image_ids=ids,pairs=[dict(left=a,right=b),dict(left=c,right=b)],spice_web=True,
                        bundle=True,trial_pairs=[1],trial=dict(zone="center",methods=["asp_bm"]))
            report=dict(selected_prefix=str(root/"none"),auxiliary=[])
            with self.assertRaisesRegex(ValidationError,"确认该 ShadowCam"):
                production_plan.make_plan(service.catalog,report,tid,local(**config))
            opts=local(**config,confirm_calibrated=True)
            result=production_plan.make_plan(service.catalog,report,tid,opts)
            snap=result["snapshot"]
            self.assertNotIn("camera_solution",snap)
            self.assertEqual(snap["options"],opts)
            self.assertEqual([s["kind"] for s in snap["steps"]],
                             ["camera","camera","trial_site","bundle","trial"])
            self.assertEqual([im["id"] for im in snap["images"] if im.get("spice_web")],[b])
            self.assertEqual(snap["steps"][2]["dependencies"],["camera-03","camera-02"])
            self.assertIn("不能直接进入地形融合","".join(snap["warnings"]))
            self.assertEqual(result["hash"],fingerprint(snap))
            self.assertEqual(production_plan.processing_steps(opts,snap["images"]),snap["steps"])

    def test_adjustment_is_private_to_pair_and_zone(self):
        rows=[dict(image(k),samples=200,lines=400,size=320000) for k in "abc"]
        trial=dict(zones=["center","weak"],methods=["asp_bm","asp_mgm"])
        opts=local(trial=trial,bundle=True)
        steps=production_plan.processing_steps(opts,rows)
        grid=dict(output=dict(width=100,height=100))
        extra=production_plan.estimate(rows,opts,grid)-production_plan.estimate(rows,local(trial=trial),grid)
        self.assertEqual(extra,2*2*2*200*400*4)
        self.assertEqual(len(set(s["id"] for s in steps)),len(steps))
        for s in steps:
            if not (p:=s.get("pair")):
                continue
            key=s["zone"]+"-"+p["id"]
            cameras=[f"camera-{i+1:02d}" for i in p["indices"]]
            if s["kind"]=="trial_site":
                self.assertEqual(s["dependencies"],cameras)
            elif s["kind"]=="bundle":
                self.assertEqual(s["dependencies"],[*cameras,"trial-site-"+key])
                self.assertIn("crop",s["tools"])
            else:
                self.assertEqual(s["kind"],"trial")
                self.assertEqual(s["dependencies"],["bundle-"+key,"trial-site-"+key])


class LocalDispatch(unittest.TestCase):
    def worker(self,opts):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        w=Worker.__new__(Worker)
        w.run=root/"synthetic"/"task"/"run"
        (w.run/"results").mkdir(parents=True)
        w.opts=opts
        rows=[]
        for k in w.opts["image_ids"]:
            source=root/(k+".cub")
            source.write_text(k)
            rows.append(dict(image(k),path=str(source),attrs=attrs(source.stat())))
        steps=production_plan.processing_steps(w.opts,rows)
        w.grid=dict(width=8,height=8)
        w.plan=dict(options=w.opts,images=rows,grids=dict(output=w.grid),steps=steps)
        w.sources=rows
        w.state=dict(hash=fingerprint(w.plan),task_id="task",completed=[],input_hashes={k:k for k in "abc"})
        w.env=dict(prefix="unused",isisdata="unused")
        w.poll=lambda *a:None
        w.verify_environment=lambda:None
        return w

    def test_trial_camera_error_does_not_block_an_independent_pair(self):
        trial=dict(zones=["center","dark"],methods=["asp_bm","asp_mgm"])
        w=self.worker(local(bundle=True,trial=trial))
        def stage(ctx):
            s=ctx.step
            if s["id"]=="camera-03":
                raise ValidationError("missing camera")
            (ctx.work/"data").write_bytes(b"ok")
            ctx.deliver("data","value.tif")
            if s["kind"]=="trial_site":
                x=trial["zones"].index(s["zone"])
                return dict(site=dict(extent=[x,0,x+1,1]))
            if s["kind"]=="trial":
                support=dict(direct_percent=85 if s["method"]=="asp_bm" else 30,inside_points=5)
                return dict(trial=dict(method=s["method"],seconds=1,success=True,cloud=support))
            return {}
        with (patch.dict(STAGES,{k:stage for k in ("camera","trial_site","bundle","trial")}),
              patch("planetary_workbench.production_worker.isolated_environment",return_value={})):
            self.assertEqual(production_pairs.run(w)["status"],"partial")
        first,second=production_pairs.trials(w.plan,w.state,{})["groups"]
        self.assertEqual(first["usable"],0)
        self.assertEqual(second["usable"],2)
        self.assertEqual(second["method"],"asp_bm")

    def test_adjusted_products_retry_only_failed_branch_and_never_fuse(self):
        # Run the original branch dispatcher, crop/adjustment publication, ASP
        # input assembly and report integrity checks. No scientific binaries.
        w=self.worker(local(bundle=True,pair_methods=["asp_mgm","asp_bm"]))
        calls=[]
        fail={1}

        def camera(ctx):
            (ctx.work/"input").write_text(ctx.image["id"])
            ctx.deliver("input","camera.cub")
            return {}

        def crop(ctx,i,window):
            side=["left","right"][i]
            text=(ctx.work/f"{side}-full.cub").read_text()
            self.assertEqual(text,ctx.opts["image_ids"][i])
            (ctx.work/f"{side}.cub").write_text(text)

        def adjust(tool,*args):
            self.assertEqual(tool,"bundle_adjust")
            n=w.step["pair"]["number"]
            calls.append(("adjust",n))
            if n in fail:
                raise ValidationError("test adjustment failed")
            folder=w.work/"ba"
            folder.mkdir()
            for suffix in ("initial","final"):
                (folder/f"run-{suffix}_residuals_stats.txt").write_text("left.cub,1,1,100\nright.cub,1,1,100\n")
            for side in ("left","right"):
                (folder/f"run-{side}.adjust").write_text(f"{n} 0 0\n1 0 0 0")
            return "Termination: CONVERGENCE"

        def match(ctx,tool,args):
            n=ctx.step["pair"]["number"]
            calls.append((tool,n))
            self.assertIn("--bundle-adjust-prefix",args)
            for side in ("left","right"):
                self.assertTrue((ctx.work/f"ba-{side}.adjust").read_text().startswith(str(n)))
            (ctx.work/"pair").mkdir()
            for suffix in ("pair/run-PC","direct-count","ray-error"):
                (ctx.work/(suffix+".tif")).write_text("t")
            return 0

        def dem(ctx):
            ctx.dependency(0,"pc")
            ctx.deliver("pc","dem.tif")
            return dict(raster=dict(coverage_percent=80))

        w.command=adjust
        with (patch.dict(STAGES,dict(camera=camera,dem=dem)),
              patch("planetary_workbench.production_worker.isolated_environment",return_value={}),
              patch("planetary_workbench.relative_adjustment.camera_chip",side_effect=crop),
              patch("planetary_workbench.relative_adjustment.locate",return_value=dict(window=[0,0,256,256])),
              patch("planetary_workbench.production_checkpoints.run_stereo",side_effect=match),
              patch("planetary_workbench.production_tools._validate",return_value=dict(inside_points=7))):
            self.assertEqual(production_pairs.run(w)["status"],"partial")
            x,y=production_pairs.status(w.plan,w.state,{})
            self.assertEqual([x["status"],y["status"]],["failed","succeeded"])
            self.assertIn("test adjustment failed",x["message"])
            self.assertEqual(calls,[("adjust",1),("adjust",2),("stereo",2)])
            calls.clear()
            fail.clear()
            w.state.update(retry_pair=x["id"],pending_errors=w.state["branch_errors"])
            self.assertEqual(production_pairs.run(w)["status"],"succeeded")
            self.assertEqual(calls,[("adjust",1),("parallel_stereo",1)])
        self.assertEqual(production.invalid_steps(w.run,w.state,w.plan),{})
        self.assertEqual(w.opts["image_ids"],list("abc"))
        self.assertEqual(compute_chain.choices(w.plan),[])
        catalog=SimpleNamespace(store=SimpleNamespace(data_dir=w.run.parents[2]))
        with self.assertRaisesRegex(ValidationError,"联合平差"):
            terrain_fusion.prepare(catalog,{}, {},dict(pair_ids=[x["id"]]),w.run,w.state,w.plan,{})
        (w.run/"results"/("bundle-"+x["id"])/"ba-left.adjust").write_text("tampered")
        self.assertEqual(set(production.invalid_steps(w.run,w.state,w.plan)),{"bundle-"+x["id"],x["stereo"],x["dem"]})
