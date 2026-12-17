"""控制网到双景平差。只在临时目录验证，按需再用真实 ASP 和纯黑合成影像。"""

import copy
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_production as prod
from test_production_rasters import run_gdal

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.camera_diagnostic import isolated_environment
from planetary_workbench.archive_files import attrs
from planetary_workbench.control_network import frozen_pair, network_data, save_version
from planetary_workbench.domain import ValidationError
from planetary_workbench.network_adjustment import MATCH_FILE, check_pair, write_matches
from planetary_workbench.production import document
from planetary_workbench.production_plan import options
from planetary_workbench.production_worker import Worker
from planetary_workbench.relative_adjustment import solve

ASP_PREFIX = os.environ.get("PLANETARY_TEST_ASP_PREFIX")
SELECTION = {"run_id":"a"*32, "version":"b"*32}
POINTS = [[x+.25, y+.375, x-48+.25, y+.375] for y in range(50,550,60) for x in range(100,750,60)]


class NetworkAdjustment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.images = [{"id":name, "path":str(self.work/(name+".cub")), "product_id":name,
                        "level":"calibrated", "attached_camera":True, "sensor":"shadowcam",
                        "samples":768,"lines":576} for name in ("left","right")]
        self.opts = {"mode":"dem","image_ids":["left","right"],"resolution_m":10,
                     "bundle":True,"control_network":dict(SELECTION)}
        self.pair = dict(SELECTION,sha256="c"*64,matches=POINTS,
                         images=[dict(id=i["id"],path=i["path"],width=768,height=576,sha256=sha*64)
                                 for i,sha in zip(self.images,("d","e"))])

    def test_reference_scope_and_full_frame_only(self):
        opts = options(self.opts)
        self.assertEqual(opts["control_network"],SELECTION)
        check_pair(self.pair,opts,self.images)
        for change in ({"bundle":False},{"windows":[[0,0,256,256]]*2},{"auto_margin":128},
                       {"control_network":None},{"control_network":SELECTION|{"path":"x"}},
                       {"control_network":SELECTION|{"run_id":"bad"}},
                       {"mode":"camera"}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                options(self.opts|change)

    def test_images_version_order_and_coordinates_are_bound(self):
        for change in ({"attached_camera":False},{"level":"edr"},{"samples":769},{"lines":575},
                       {"path":"other.cub"},{"id":"another"}):
            images = [self.images[0]|change, self.images[1]]
            with self.subTest(change=change), self.assertRaises(ValidationError):
                check_pair(self.pair,self.opts,images)
        for change in ({"version":"f"*32},{"sha256":"not a digest"},{"matches":POINTS[:29]},
                       {"images":self.pair["images"][::-1]}):
            with self.assertRaises(ValidationError):
                check_pair(self.pair|change,self.opts,self.images)
        for bad in ([0,1,2,-1],[True,1,1,1],[0,1,768,0],[0,576,0,0],[0,1,2],[0,0,float("inf"),0]):
            with self.assertRaises(ValidationError):
                check_pair(self.pair|{"matches":[bad]+POINTS},self.opts,self.images)

    def test_solve_does_not_run_feature_detection_or_discard_provenance(self):
        plan = {"control_network":self.pair,"images":self.images}
        def copy_input(index,name):
            (self.work/name).write_bytes(b"fake")
            return self.pair["images"][index]["sha256"]
        def command(tool,*args):
            self.assertEqual(tool,"bundle_adjust")
            self.assertIn("--skip-matching",args)
            self.assertEqual(args[args.index("--match-files-prefix")+1], "control/run")
            self.assertNotIn("--ip-per-tile",args)
            self.assertNotIn("--ip-detect-method",args)
            self.assertTrue((self.work/MATCH_FILE).is_file())
            base = self.work / "ba"
            base.mkdir()
            for stage in ("initial","final"):
                (base / f"run-{stage}_residuals_stats.txt").write_text(
                    "left.cub, 0.3, 0.2, 95\nright.cub, 0.2, 0.1, 95\n")
            for side in ("left","right"):
                (base/f"run-{side}.adjust").write_text("0 0 0\n1 0 0 0")
            return "Loaded 99 matches from all files.\nTermination: CONVERGENCE"
        ctx = SimpleNamespace(plan=plan,opts=options(self.opts),work=self.work,dependency=copy_input,
                              command=command,deliver=Mock())
        result = solve(ctx)
        ctx.deliver.assert_any_call(MATCH_FILE,"control-left__right.match","control_match")
        self.assertFalse(result["control_points"])
        self.assertEqual(result["control_network"],SELECTION|{"count":99,"pixel_origin":0,"sha256":"c"*64})
        ctx.dependency = Mock(return_value="f"*64)
        with self.assertRaisesRegex(ValidationError,"摘要"):
            solve(ctx)

    def test_frozen_copy_is_checked_during_execution_and_resume(self):
        fixture = prod.PlansAndRuns()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.store.update_task(fixture.tid,{"task":{"name":"控制网"},"revision":1,"bounds":prod.BOUNDS})
        for name in ("campt","bundle_adjust","stereo","stereo_parse","stereo_pprc","stereo_corr",
                     "stereo_rfne","stereo_fltr","stereo_tri","point2dem"):
            fixture.tool(name,"raise SystemExit(1)")
        pair = copy.deepcopy(self.pair)
        ids = []
        for i,source in enumerate(pair["images"]):
            path = prod.shadow(fixture.root / f"cam{i}.cub",f"M01314280{i}SE",raw=False,lines=576)
            tables = "".join(f"Object = Table\nName = {name}\nEnd_Object\n" for name in
                            ("InstrumentPointing","InstrumentPosition","BodyRotation","SunPosition"))
            data = path.read_bytes()
            label = data[:4096].split(b"\nEnd\n")[0] + b"\n" + tables.encode() + b"End\n"
            label = label.replace(b"2023-01-04",f"2023-01-0{i+4}".encode())
            path.write_bytes(label.ljust(4096,b" ")+data[4096:])
            ids.append(fixture.add_input(path))
            source.update(path=str(path),id=ids[-1],width=3072,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        root = fixture.path / "control" / fixture.tid / SELECTION["run_id"]
        root.mkdir(parents=True)
        control = dict(id=root.name, task_id=fixture.tid, revision=2, options={}, status="succeeded", versions=[])
        raw = dict(images=[], algorithm="synthetic",
                   pairs=[dict(left=0,right=1,model="affine",matrix=[[1,0,-48],[0,1,0]],
                               matches=[[i,i,*p,0.3,0.1] for i,p in enumerate(POINTS)]
                                       + [[99,99,50,100,2,100,.9,7]])])
        for image in pair["images"]:
            info = Path(image["path"]).stat()
            raw["images"].append(dict(image,attrs=attrs(info),mtime_ns=info.st_mtime_ns,
                                      size=info.st_size,metadata_signature="none",features=100))
        network = network_data(control,raw,{"cell_limit":0})
        save_version(root, control, network)
        binding = dict(run_id=root.name, version=network["version"])
        pair.update(binding, sha256=control["versions"][0]["sha256"])
        self.assertEqual(frozen_pair(fixture.path,fixture.tid,binding,ids),pair)
        reverse = frozen_pair(fixture.path,fixture.tid,binding,ids[::-1])
        self.assertEqual(reverse["matches"], [p[2:]+p[:2] for p in POINTS])
        self.assertEqual(reverse["images"],pair["images"][::-1])
        opts = self.opts|{"image_ids":ids,"confirm_calibrated":True,"control_network":binding}
        jobs = fixture.jobs
        with patch.object(jobs,"_launch") as launch:
            launch.side_effect = lambda folder,state,*args: atomic_json(folder/"state.json",state)
            payload = fixture.payload(opts)
            data_path = root/"versions"/binding["version"]/"network.json"
            original = data_path.read_bytes()
            data_path.write_bytes(original+b" ")
            with self.assertRaisesRegex(ValidationError,"内容已变化"):
                jobs.start(fixture.tid,payload)
            data_path.write_bytes(original)
            state = jobs.start(fixture.tid,payload)
            run = jobs._run(fixture.tid,state["id"])
            self.assertEqual(document(run/"snapshot.json")["control_network"],pair)
            worker = Worker(run,(),state["hash"])
            worker.inputs()
            # 恢复只依赖已锁定的网版本，原控制网目录可以离线。
            root.rename(root.with_name("offline"))
            jobs.control(fixture.tid,state["id"],"resume")
            self.assertEqual(launch.call_count,2)
            worker.network_hashes[ids[0]] = "0"*64
            with self.assertRaisesRegex(ValidationError,"SHA-256"):
                worker.inputs()

    @unittest.skipUnless(ASP_PREFIX,"设置 PLANETARY_TEST_ASP_PREFIX 核对真实 ASP 读入和求解")
    def test_real_asp_binary_read_and_solve_without_detectable_texture(self):
        # 两张全黑影像无法自动匹配，针孔相机朝向月球北极，基线 48 m。
        run_gdal(self.work, ASP_PREFIX, """from osgeo import gdal
gdal.UseExceptions()
for name, x in [('left',0),('right',48)]:
    ds = gdal.GetDriverByName('GTiff').Create(name+'.tif',768,576,1,gdal.GDT_Byte)
    ds.GetRasterBand(1).Fill(0)
    ds = None
    with open(name+'.tsai','w') as stream:
        stream.write(f'''VERSION_3
fu = 1000
fv = 1000
cu = 384
cv = 288
u_direction = 1 0 0
v_direction = 0 1 0
w_direction = 0 0 1
C = {x} 0 1738400
R = 1 0 0 0 -1 0 0 0 -1
pitch = 1
NULL
''')
""","")
        flags = write_matches(self.work,POINTS)
        binary = Path(ASP_PREFIX) / "bin"
        env = isolated_environment(ASP_PREFIX,None,str(self.work),{})
        def asp(*args):
            return subprocess.check_output(args,cwd=self.work,env=env,stderr=subprocess.STDOUT,
                                           timeout=90,text=True)
        asp(binary/"python","-I","-B",binary/"parse_match_file.py",MATCH_FILE,"parsed.txt")
        lines = (self.work/"parsed.txt").read_text().splitlines()
        self.assertEqual(lines[0],"99 99")
        coords = [[float(v) for v in line.split()[:2]] for line in lines[1:]]
        self.assertEqual(coords,[p[:2] for p in POINTS]+[p[2:] for p in POINTS])
        log = asp(binary/"bundle_adjust","-t","pinhole","--datum","D_MOON",*flags,"--threads","2",
                  "--num-passes","2","--tri-weight","0.1","--min-matches","30",
                  "left.tif","right.tif","left.tsai","right.tsai","-o","ba/run")
        self.assertIn("Loaded 99 matches from all files",log)
        self.assertRegex(log,r"Termination:\s+CONVERGENCE")
        for side in ("left","right"):
            self.assertTrue((self.work/f"ba/run-{side}.adjust").is_file())
            self.assertIn(f"{side}.tif, 0, 0, 99",(self.work/"ba/run-final_residuals_stats.txt").read_text())
