"""控制网后台运行、不可变筛选版本及与本地目录和实算的衔接。"""
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from planetary_workbench.control_network import frozen_pair
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import ACTIVE
from planetary_workbench.service import WorkbenchService
from test_control_match import BUILD, PREFIX


class NetworkServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "state"
        self.s = WorkbenchService(self.db)
        self.tid = self.s.store.create_task({"name":"测试构网"})["id"]
        self.net = self.s.control

    def add(self, *names):
        for name in names:
            self.s.catalog.import_path(self.tid, str(self.root / name))
        inputs = {item["name"]:item["id"] for item in self.net.overview(self.tid)["inputs"]}
        return [inputs[name] for name in names]

    def test_overview_reports_planning_limit(self):
        from planetary_workbench import control_edges
        self.assertEqual(self.net.overview(self.tid)["max_edges"],control_edges.MAX_EDGES)

    def wait(self, ident):
        end = time.monotonic()+60
        while time.monotonic()<end:
            run = next(s for s in self.net.history(self.tid) if s["id"]==ident)
            if run["status"] not in ACTIVE:
                return run
            time.sleep(.08)
        self.net.cancel(self.tid,ident)
        self.fail("构网超时")

    def test_start_validation_stop_slot_and_duplicate_contents(self):
        for name in ("left.tif","right.tif","identical.tif"):
            (self.root / name).write_text("right" if name=="right.tif" else "left")
        left, right, same = self.add("left.tif","right.tif","identical.tif")
        for ids in ([left],[left,left],[left,"unknown"],[left,12]):
            with self.assertRaises(ValidationError):
                self.net.start(self.tid,{"ids":ids})
        prefix = self.root / "test-prefix"
        (prefix / "bin").mkdir(parents=True)
        script = prefix/"bin/python"
        script.write_text("#!"+sys.executable+"\nimport time\ntime.sleep(15)\n")
        script.chmod(0o700)
        self.s.dependencies.configure({"prefix":str(prefix),"isisdata":None})
        request = {"ids":[left,right]}
        ident = self.net.start(self.tid,request)["id"]
        try:
            with self.assertRaises(ConflictError):
                self.net.start(self.tid,request)
        finally:
            self.net.cancel(self.tid,ident)
        run = self.wait(ident)
        self.assertEqual((run["status"],run["versions"]),("cancelled",[]))
        with self.assertRaises(ConflictError):
            self.net.cancel(self.tid,ident)
        run = self.wait(self.net.start(self.tid,{"ids":[left,same]})["id"])
        self.assertEqual(run["status"],"failed")
        self.assertIn("完全相同",run["message"])

    @unittest.skipUnless(PREFIX, "需要 GDAL 和 OpenCV")
    def test_real_network_versions_export_integrity_and_task_isolation(self):
        self.s.dependencies.configure({"prefix":str(PREFIX), "isisdata":None})
        env = child_environment(PREFIX)
        env.update(HOME=str(self.root), TMPDIR=str(self.root), GDAL_PAM_ENABLED="NO")
        subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",BUILD],
                       cwd=self.root, env=env, check=True, timeout=50)
        ids = self.add("原图.tif", "dark.cub", "nac.img", "flat.tif")
        rid = self.net.start(self.tid,{"ids":ids})["id"]
        run = self.wait(rid)
        self.assertEqual(run["status"],"succeeded",run["message"])
        self.assertEqual(run["completed"],run["total"])
        self.net = WorkbenchService(self.db).control
        orig = run["versions"][0]["id"]
        args = self.tid, rid
        before = self.net.detail(*args, orig)
        self.assertFalse(before["stale"])
        self.assertEqual(before["summary"]["components"],[[0,1,2],[3]])
        self.assertGreater(before["summary"]["points"],100)
        self.assertTrue(self.net.image(*args,"0").startswith(b"\x89PNG"))
        with self.assertRaises(ValidationError):
            self.net.image(*args,"4")
        other = self.s.store.create_task({"name":"其他任务"})["id"]
        self.assertFalse(self.net.history(other))
        with self.assertRaises((KeyError,ValidationError)):
            self.net.detail(other,rid,orig)
        payload = dict(base_version=orig,excluded=[before["points"][0]["id"]],save=False)
        preview = self.net.filter(*args,payload)
        self.assertIsNone(preview["version"])
        self.assertEqual(len(self.net.history(self.tid)[0]["versions"]),1)
        saved = self.net.filter(*args,payload | {"save":True})
        self.assertEqual(saved["summary"],preview["summary"])
        self.assertEqual(saved["points"],before["points"][1:])
        self.assertEqual(before,self.net.detail(*args,orig))
        latest = self.net.history(self.tid)[0]["versions"][0]["id"]
        self.assertEqual(saved["version"],latest)
        strict = self.net.filter(*args,dict(base_version=latest,filters={"min_views":4},save=False))
        self.assertEqual(strict["points"],[])
        self.assertEqual(strict["summary"]["excluded"],1)
        data = json.loads(self.net.export(*args,latest,"export.json")[0])
        rows = list(csv.DictReader(io.StringIO(self.net.export(*args,latest,"export.csv")[0].decode("utf-8-sig"))))
        self.assertEqual(len(rows),data["summary"]["measures"])
        _, x, y = data["points"][0]["measures"][0]
        self.assertEqual((float(rows[0]["sample_1based"]),float(rows[0]["line_1based"])),(x+1,y+1))
        binding = dict(run_id=rid, version=latest)
        forward = frozen_pair(self.db,self.tid,binding,ids[:2])
        reverse = frozen_pair(self.db,self.tid,binding,ids[:2][::-1])
        self.assertGreater(len(forward["matches"]),30)
        self.assertEqual([m[2:]+m[:2] for m in forward["matches"]],reverse["matches"])
        (self.root/"dark.cub").write_bytes(b"changed")
        historic = self.net.detail(*args,latest)
        self.assertTrue(historic["stale"])
        self.assertEqual([historic["images"][i]["name"] for i in historic["stale_images"]], ["dark.cub"])
        self.assertEqual(self.net.review(*args,dict(version=latest))["stale_images"], historic["stale_images"])
        with self.assertRaises(ValidationError):
            frozen_pair(self.db,self.tid,binding,ids[:2])
        folder = self.db/"control"/self.tid/rid
        for rel,action in (("source/0.png", lambda: self.net.image(*args,"0")),
                           ("source/matches.json",lambda: self.net.filter(*args,payload)),
                           (f"versions/{latest}/network.json",lambda: self.net.detail(*args,latest))):
            (folder/rel).write_bytes(b"{}")
            with self.assertRaisesRegex(ValidationError,"已变化"):
                action()
