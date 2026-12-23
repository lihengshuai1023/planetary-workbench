"""独立 YOLO 命令的检测表在同一任务中直接交给 MatchCrater。"""
import csv
import json
import os
from pathlib import Path
import shutil
import sys
import time
import unittest
from unittest.mock import patch

from planetary_workbench import command_api
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import ACTIVE, digest
from test_command_jobs import CommandFixture
from test_matchcrater import GTIFF, HEADER


# 用图像副本的最后一个字节编码坑中心位置，验证按图像对应而非文件名或顺序拼接。
RUNNER = r"""
import base64, json, sys
from pathlib import Path
confidence = float(sys.argv[sys.argv.index('--conf') + 1])
for image in [Path(arg) for arg in sys.argv if arg.endswith(('.tif', '.tiff'))]:
    x = image.read_bytes()[-1]
    text = 'id,x,y,w,h,conf,r\n'
    if x:
        text += f'0,{x},12,6,6,{confidence},6\n'
    image.with_suffix('.csv').write_text(text)
    if '--draw' in sys.argv:
        png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
        image.with_suffix('.png').write_bytes(base64.b64decode(png))
    data = dict(size=[50, 60], count=int(bool(x)), device='cpu')
    Path('.'+image.stem+'.json').write_text(json.dumps(data))
"""


MATCHER = r"""
import csv, sys
from pathlib import Path
a, b = [v.split('=')[1] for v in sys.argv[1:3]]
folder = Path('matches', a+'_'+b)
folder.mkdir()
coords = {}
for stem in (a,b):
    x = Path('images', stem+'.tif').read_bytes()[-1]
    with Path('csv', stem+'.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    if not x:
        assert rows == []
        (folder/'match.log').write_text('FALSE\n')
        sys.exit(255)
    row, = rows
    assert float(row['x']) == x
    coords[stem] = x
for m,n in ((a,b), (b,a)):
    for side,src in [('L',m), ('R',n)]:
        key = folder/f'{m}__{n}_{side}.key'
        key.write_text(f'IC\nCrater_Matched_Points\n50\n60\n1\nP20m_1 {coords[src]} 12\n')
(folder/'match.log').write_text('TRUE\n')
"""


def register(service, task, path):
    service.catalog.import_path(task, str(path))
    return next(row["id"] for row in service.catalog.references(task) if row["path"] == str(path))


def output(run, name):
    return next(Path(item["path"]) for item in run["outputs"] if item["name"] == name)


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class YoloHandoff(CommandFixture):
    def setUp(self):
        super().setUp()
        prefix = self.root / "tools"
        (prefix / "bin").mkdir(parents=True)
        for name, contents in (("MatchCrater", MATCHER), ("gdalinfo", f"print({json.dumps(GTIFF)!r})")):
            program = prefix / "bin" / name
            program.write_text("#!/usr/bin/python3 -B\n" + contents + "\n")
            program.chmod(0o755)
        self.service.dependencies.configure({"prefix": str(prefix), "isisdata": None})
        detector = prefix / "crater.py"
        self.weights = prefix / "v8x.pt"
        for path in (detector, prefix / "utils.py", self.weights):
            path.write_text("fixture")
        self.runner = prefix / "模拟 检测.py"
        self.runner.write_text(RUNNER)
        for mock in (patch("planetary_workbench.yolo_crater._locations",
                           return_value=(Path(sys.executable), detector)),
                     patch("planetary_workbench.yolo_crater._RUNNER", self.runner)):
            mock.start()
            self.addCleanup(mock.stop)
        self.paths, self.images = [], []
        for i, x in enumerate((14, 19, 25, 0)):
            path = self.root / f"区 {i}" / ("同名.tiff" if i < 2 else "extra.tif")
            path.parent.mkdir()
            path.write_bytes(b"II*\0" + bytes([x]))
            self.paths.append(path)
            self.images.append(register(self.service, self.tid, path))

    def api(self, action, body=None, task=None):
        return command_api.dispatch(self.service, task or self.tid, action,
                                    "POST" if body is not None else "GET", lambda: body)

    def choices(self, task=None):
        detail = self.api(["detail", "matchcrater"], task=task)
        return next(p for p in detail["parameters"] if p["name"] == "DETECTIONS")

    def test_detection_to_matching_by_identity_reorders_and_ignores_local_csv(self):
        before = [digest(p) for p in self.paths]
        run = self.execute("yolo_crater", IMAGES=self.images[:3], CONF="0.42", OUTPUT="sample", DRAW="false")
        self.assertEqual(run["engine"], "custom")
        self.assertTrue(output(run,"sample-summary.csv").is_file())
        self.assertFalse(any(f["name"].endswith(".png") for f in run["outputs"]))
        for i, x in enumerate((14, 19, 25), 1):
            with output(run, f"sample-{i:03d}.csv").open(encoding="utf-8-sig") as stream:
                self.assertEqual(stream.readline().strip(), HEADER.strip())
                row, = csv.reader(stream)
            self.assertEqual((float(row[1]),float(row[5])), (x,0.42))
        choice = self.choices()
        self.assertEqual(choice["options"], [run["id"]])
        self.assertEqual(choice["option_details"][0]["images"], self.images[:3])
        for path in self.paths:
            path.with_suffix(".csv").write_text("旧检测表不应参与本次匹配")
        result = self.execute("matchcrater", IMAGES=self.images[1::-1], DETECTIONS=[run["id"]])
        table = self.api([result["id"],"table","crater-matches.csv"])
        match = dict(zip(table["headers"], table["rows"][0]))
        self.assertEqual((float(match["x1_px"]),float(match["x2_px"])), (19,14))
        self.assertNotEqual(match["left"], match["right"])
        self.assertEqual(before, [digest(p) for p in self.paths])

    def test_control_uses_matched_shas_for_same_named_orthos(self):
        from planetary_workbench.archive_files import attrs
        from planetary_workbench import control_craters as craters
        run=self.execute("yolo_crater",IMAGES=self.images[:2],OUTPUT="network")
        def view(p):
            return dict(path=str(p),sha256=digest(p),attrs=attrs(p.stat()))
        selected=view(self.paths[1])
        data=craters._bound(self.service,self.tid,selected,run["id"])
        self.assertEqual(data,output(run,"network-002.csv").read_bytes())
        self.assertNotEqual(data,output(run,"network-001.csv").read_bytes())
        for wrong in (view(self.paths[2]),dict(selected,sha256="a"*64),dict(selected,attrs=[])):
            with self.assertRaises(ValidationError):
                craters._bound(self.service,self.tid,wrong,run["id"])
        output(run,"network-002.csv").write_bytes(output(run,"network-001.csv").read_bytes())
        with self.assertRaises(ValidationError):
            craters._bound(self.service,self.tid,selected,run["id"])

    def test_multiple_single_scene_runs_and_empty_table(self):
        selected = [self.images[0], self.images[2], self.images[3]]
        runs = [self.execute("yolo_crater", IMAGES=[image]) for image in selected]
        self.assertEqual(output(runs[2], "yolo-001.csv").read_text(encoding="utf-8-sig").strip(), HEADER.strip())
        result = self.execute("matchcrater", IMAGES=selected, DETECTIONS=[r["id"] for r in reversed(runs)])
        table = self.api([result["id"], "table", "crater-summary.csv"])
        self.assertEqual([row[-1] for row in table["rows"]], ["1", "0", "0"])

    def test_preview_images_bound_to_task_and_verified_output(self):
        run = self.execute("yolo_crater", IMAGES=self.images[:2], DRAW="true")
        self.assertEqual({f["name"] for f in run["outputs"]}, {
            "yolo-summary.csv", "yolo-001.csv", "yolo-002.csv", "yolo-001.png", "yolo-002.png",
        })
        self.assertEqual([r["png"] for r in run["detections"]], ["yolo-001.png", "yolo-002.png"])
        png = output(run, "yolo-001.png")
        self.assertEqual(self.jobs.image(self.tid, run["id"], png.name), png.read_bytes())
        other = self.service.store.create_task({"name": "其他任务"})["id"]
        with self.assertRaises((KeyError, ValidationError)):
            self.jobs.image(other, run["id"], png.name)
        with self.assertRaises(ValidationError):
            self.jobs.image(self.tid, run["id"], "yolo-001.csv")
        # 互换两个具有相同头部和内容的文件，文件身份仍已改变。
        output(run, "yolo-002.png").replace(png)
        with self.assertRaises(ValidationError):
            self.jobs.image(self.tid, run["id"], png.name)

    def test_altered_detection_input_order_rejected(self):
        run = self.execute("yolo_crater", IMAGES=self.images[:2])
        body = dict(name="matchcrater", params=dict(IMAGES=self.images[:2], DETECTIONS=[run["id"]]))
        self.jobs.preview(self.tid, body)
        path = output(run, "yolo-001.csv").parents[1] / "plan.json"
        plan = json.loads(path.read_text())
        plan["sources"].reverse()
        path.write_text(json.dumps(plan))
        with self.assertRaises(ValidationError):
            self.jobs.preview(self.tid, body)

    def test_missing_source_digest_cannot_bypass_image_check(self):
        run = self.execute("yolo_crater", IMAGES=self.images[:2])
        state = output(run, "yolo-001.csv").parents[1] / "state.json"
        record = json.loads(state.read_text())
        record["detections"][0].pop("image_sha256")
        state.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValidationError, "重新检测"):
            self.jobs.preview(self.tid, dict(name="matchcrater",
                                             params=dict(IMAGES=self.images[:2], DETECTIONS=[run["id"]])))

    def test_no_fallback_for_uncovered_or_ambiguous_images(self):
        first = self.execute("yolo_crater", IMAGES=self.images[:2])
        second = self.execute("yolo_crater", IMAGES=self.images[:1])
        params = dict(IMAGES=self.images[:2], DETECTIONS=[first["id"]])
        self.paths[2].with_suffix(".csv").write_text(HEADER)
        for change in (dict(IMAGES=self.images[1:3]), dict(DETECTIONS=[first["id"],second["id"]]),
                       dict(CSV_DIR=str(self.root)), dict(DETECTIONS=[first["id"],first["id"]])):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.jobs.preview(self.tid, dict(name="matchcrater", params=params | change))
        other = self.service.store.create_task({"name":"其他任务"})["id"]
        ids = [register(self.service,other,p) for p in self.paths[:2]]
        self.assertFalse(self.choices(other)["options"])
        with self.assertRaises((KeyError,ValidationError)):
            self.jobs.preview(other, dict(name="matchcrater", params=dict(params,IMAGES=ids)))

    def test_changed_detection_or_source_invalidates_match(self):
        run = self.execute("yolo_crater", IMAGES=self.images[:2])
        body = dict(name="matchcrater", params=dict(IMAGES=self.images[:2], DETECTIONS=[run["id"]]))
        preview = self.jobs.preview(self.tid, body)
        output(run,"yolo-001.csv").write_text(HEADER)
        with self.assertRaises((ConflictError, ValidationError)):
            self.jobs.start(self.tid, dict(body,token=preview["token"]))
        fresh = self.execute("yolo_crater", IMAGES=self.images[:2])
        self.paths[1].write_bytes(b"II*\0changed")
        with self.assertRaises(ValidationError):
            self.jobs.preview(self.tid, dict(name="matchcrater",
                                           params=dict(IMAGES=self.images[:2],DETECTIONS=[fresh["id"]])))

    def test_model_change_invalidates_preview_and_invalid_detections_are_not_offered(self):
        body = dict(name="yolo_crater", params=dict(IMAGES=[self.images[0]]))
        preview = self.jobs.preview(self.tid,body)
        self.weights.write_text("different weights")
        with self.assertRaises((ConflictError,ValidationError)):
            self.jobs.start(self.tid,dict(body,token=preview["token"]))
        self.runner.write_text(RUNNER.replace("x = image.read_bytes()[-1]", "x = 55"))
        run = self.wait(self.start("yolo_crater", IMAGES=self.images[:2]))
        self.assertEqual(run["status"],"failed")
        self.assertFalse(run["outputs"])
        self.assertFalse(self.choices()["options"])

    def test_preview_ranges_and_presets(self):
        for invalid in (dict(CONF="2"), dict(TILE="-1"), dict(IMGSZ="641"), dict(TILE="129"),
                        dict(TILE="1024", LARGE_TILE="1024"), dict(LOW="55",HIGH="54"),
                        dict(MIN_ASPECT="4",MAX_ASPECT="2"),dict(DEVICE="bad")):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.jobs.preview(self.tid, dict(name="yolo_crater", params=dict(IMAGES=self.images[:1], **invalid)))
        saved = self.api(["presets"], dict(name="yolo_crater",title="较严格",params={"CONF":"0.65"}))
        self.assertEqual(saved[0]["params"], {"CONF":"0.65"})
        with self.assertRaises(ValidationError):
            self.api(["presets"], dict(name="matchcrater",title="无效",params={"DETECTIONS":["f"*32]}))


@unittest.skipUnless(os.getenv("PLANETARY_TEST_YOLO_EXAMPLE"), "可选真实 YOLO 与 ShadowCam 两景正射样例")
class RealYoloHandoff(CommandFixture):
    def test_shadowcam_orthos_with_no_sidecars(self):
        source = Path(os.environ["PLANETARY_TEST_YOLO_EXAMPLE"]) / "orthos"
        ids, original = [], {}
        for name in ("M046527657SC", "M046534678SC"):
            path = self.root / (name + ".tif")
            shutil.copyfile(source / path.name, path)
            original[path] = digest(path)
            ids.append(register(self.service, self.tid, path))
        run = self.start("yolo_crater", IMAGES=ids, DEVICE="cpu", CONF="0.32", DRAW="true")
        end = time.monotonic() + 120
        while time.monotonic() < end and run["status"] in ACTIVE:
            time.sleep(0.3)
            run = next(r for r in self.jobs.history(self.tid) if r["id"] == run["id"])
        if run["status"] in ACTIVE:
            self.jobs.cancel(self.tid, run["id"])
            self.wait(run)
            self.fail("YOLO 检测超过 120 秒")
        self.assertEqual(run["status"],"succeeded",(run["message"],run["log"][-800:]))
        self.assertEqual(len(run["outputs"]), 5)
        centers = {}
        for i in (1,2):
            self.assertTrue(self.jobs.image(self.tid, run["id"], f"yolo-{i:03d}.png").startswith(b"\x89PNG\r\n\x1a\n"))
            with output(run,f"yolo-{i:03d}.csv").open(encoding="utf-8-sig") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, HEADER.strip().split(","))
                points = [(float(row["x"]), float(row["y"])) for row in reader]
            self.assertGreater(len(points), 10)
            self.assertEqual(run["detections"][i-1]["count"], len(points))
            self.assertEqual(run["detections"][i-1]["image_sha256"], list(original.values())[i-1])
            centers[i] = set(points)
        self.assertFalse(list(self.root.glob("*.csv")))
        result = self.execute("matchcrater", IMAGES=ids, DETECTIONS=[run["id"]],
                              OFFSET="4.1 6.6", VARIANCE="0.5 0.5", DOMAIN_RANGE="51")
        with output(result,"crater-matches.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        self.assertGreater(len(rows),10)
        for row in rows:
            for i in (1,2):
                self.assertIn((float(row[f"x{i}_px"]), float(row[f"y{i}_px"])), centers[i])
                self.assertAlmostEqual(float(row[f"map_x{i}"]), 21900+2.5*float(row[f"x{i}_px"]))
                self.assertAlmostEqual(float(row[f"map_y{i}"]), -17600-2.5*float(row[f"y{i}_px"]))
        self.assertTrue(all(digest(path)==checksum for path,checksum in original.items()))
