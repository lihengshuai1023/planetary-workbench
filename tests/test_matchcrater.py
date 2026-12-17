"""MatchCrater 表单与真实命令作业。默认只使用独立临时库和模拟工具。"""
import csv
import hashlib
import json
import os
from pathlib import Path
import unittest

from planetary_workbench import matchcrater as crater
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from test_command_jobs import CommandFixture


HEADER = "id,x,y,w,h,conf,r\n"
ROWS = "5,30.0,12.0,6.0,6.0,0.6,3.0\n"
GTIFF = {"size": [50, 60], "driverShortName": "GTiff", "coordinateSystem": {"wkt": "Moon"},
         "geoTransform": [10, 2, 0, 100, 0, -2]}
FAKE_MATCHER = """
from pathlib import Path
import sys
a, b = (arg.split("=")[1] for arg in sys.argv[1:3])
assert sys.argv[3:5] == ["--filter", "true"]
assert Path("cfg/path.cfg").read_text().splitlines()[0] == "tifPath images/"
assert "DOMAIN_RANGE 51" in Path("cfg/config.cfg").read_text().splitlines()
assert Path("images", a+".tif").exists() and Path("images", b+".tif").exists()
out=Path("matches",a+"_"+b)
out.mkdir()
if "input-003" in [a,b]:
    (out / "match.log").write_text("FALSE\\n")
    sys.exit(255)
(out / "match.log").write_text("Before ransac: 2\\nAfter ransac: 1\\nTRUE\\n")
for first, second in ((a,b), (b,a)):
    for side, src in [("L",first),("R",second)]:
        name = first + "__" + second + "_" + side + ".key"
        x = "30" if src == a else "35"
        (out/name).write_text("IC\\nCrater_Matched_Points\\n50\\n60\\n1\\nP20m_1 "+x+" 12\\n")
"""


class MatchCrater(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "env"
        (self.prefix/"bin").mkdir(parents=True)
        self.script("MatchCrater", FAKE_MATCHER)
        self.script("gdalinfo", f"print({json.dumps(GTIFF)!r})")
        self.definition = crater.detail(self.prefix)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})
        folder = self.root / "有 空格"
        self.images, self.tables = folder / "images", folder / "csv"
        self.images.mkdir(parents=True)
        self.tables.mkdir()
        self.paths = [self.images / name for name in ("左片.tiff", "right.tif", "third.tif")]
        self.csv = [self.tables / "左片.csv", self.tables / "right.tif.csv", self.tables / "third.csv"]
        self.ids, self.sources = [], []
        for i, (image, table) in enumerate(zip(self.paths,self.csv), 1):
            image.write_bytes(b"II*\0test " + str(i).encode())
            table.write_text(HEADER + ROWS)
            self.service.catalog.import_path(self.tid, str(image))
            self.ids.append(next(r["id"] for r in self.service.catalog.references(self.tid)
                                 if r["path"] == str(image)))
            self.sources.append(dict(path=str(image),local=f"input-{i:03d}"+image.suffix))

    def script(self, name, content):
        path = self.prefix / "bin" / name
        path.write_text("#!/usr/bin/python3 -B\n" + content + "\n")
        path.chmod(0o755)

    def plan(self, n=2, **params):
        args = crater.validate(self.definition, {"IMAGES":self.ids[:n], **params})
        return crater.plan(self.definition, args, self.sources[:n])

    def test_form_defaults_and_guidance(self):
        default = self.plan()
        self.assertEqual(default["argvs"][0], [str(self.prefix/"bin/MatchCrater"), "--N1=input-001",
                                                "--N2=input-002", "--filter", "true"])
        self.assertEqual(default["config"]["DOMAIN_RANGE"], "50")
        self.assertEqual(len(default["config"]), 10)
        guided = self.plan(OFFSET="-5 8.8", VARIANCE="2,0", FILTER="false")
        self.assertEqual(guided["argvs"][0][-3:], ["false", "--offset=-5,8.8", "--variance=2,0"])
        self.assertEqual(crater.validate(self.definition, {"DOMAIN_RANGE":"51"}, partial=True),
                         {"DOMAIN_RANGE":"51"})
        for invalid in [dict(OFFSET="5 0"), dict(OFFSET="1 -5",VARIANCE="0 0"),
                        dict(OFFSET="0 1", VARIANCE="2 -3"), dict(FILTER="x"), dict(ANGLE_TOLERANCE="NaN"),
                        dict(SEARCH_RANGE="0"), dict(NUM_RATIO="1.1"), dict(AREA_TOLERANCE_RATIO="0.4"),
                        dict(OUTPUT="dir/escape"), dict(OUTPUT="a.tif"), dict(CSV_DIR="./csv"),
                        dict(n=3, OFFSET="1 0", VARIANCE="2 3"), dict(n=1), dict(command="x")]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.plan(**invalid)
        with self.assertRaises(ValidationError):
            crater.validate(self.definition, {"CSV_DIR":str(self.tables)}, partial=True)

    def test_csv_resolution(self):
        self.assertEqual(self.plan()["csv"], list(map(str, self.csv[:2])))
        other = self.images / "左片.csv"
        other.write_text(HEADER)
        with self.assertRaisesRegex(ValidationError, "多份"):
            self.plan()
        self.assertEqual(self.plan(CSV_DIR=str(self.tables))["csv"][0], str(self.csv[0]))
        self.csv[1].rename(self.tables / "different.csv")
        with self.assertRaisesRegex(ValidationError, "缺少"):
            self.plan(CSV_DIR=str(self.tables))

    def test_prepare_rejects_invalid_grid_and_bad_table(self):
        for grid, content, message in [
            (dict(GTIFF, coordinateSystem={"wkt":"other"}), HEADER, "不一致"),
            (dict(GTIFF, geoTransform=[1, 0, 0, 0, 0, 0]), HEADER, "GeoTIFF"),
            (GTIFF, "id,x,y\n", "表头"),
            (GTIFF, HEADER + ROWS + ROWS, "编号"),
            (GTIFF, HEADER + "1,50,12,6,6,0.6,3\n", "坐标"),
            (GTIFF, HEADER + "1,30,12,6,6,NaN,3\n", "置信度"),
        ]:
            with self.subTest(grid=grid, contents=content):
                job = self.plan()
                files = self.root / str(len(list(self.root.iterdir())))
                files.mkdir()
                for i, local in enumerate(job["images"]):
                    stem = Path(local).stem
                    (files/local).write_bytes(b"test")
                    (files/(stem+".csv")).write_text(content if i else HEADER)
                    (files/("."+stem+".json")).write_text(json.dumps(grid if i else GTIFF))
                with self.assertRaisesRegex(ValidationError, message):
                    crater.prepare(files, job)

    def test_bad_key_and_incomplete_log(self):
        path = self.root / "a.key"
        for row in ("P20m_2 2 1", "P20m_1 nan 1", "P20m_1 50 1", "P20m_1 2 3\nP20m_2 2 4"):
            path.write_text("IC\nCrater_Matched_Points\n50\n60\n1\n" + row + "\n")
            with self.assertRaises(ValidationError):
                list(crater._key(path,(50,60)))
        pair = self.root / "matches/input-001_input-002"
        pair.mkdir(parents=True)
        (pair/"match.log").write_text("FALSE\nmore\n")
        job = self.plan()
        self.assertFalse(crater.no_candidates(self.root, job["argvs"][0]))
        with self.assertRaisesRegex(ValidationError, "终止状态"):
            crater.finish(self.root, job)

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_pair_batch_and_reverse_correspondence(self):
        before = {f:f.read_bytes() for f in self.paths + self.csv}
        result = self.execute("matchcrater", IMAGES=self.ids, DOMAIN_RANGE="51")
        self.assertEqual(len(result["argvs"]), 3)
        self.assertEqual(result["pair_returncodes"], [0, 255, 255])
        self.assertEqual(result["returncode"], 0)
        self.assertIn("1/3", result["message"])
        files = {o["name"]:Path(o["path"]) for o in result["outputs"]}
        self.assertEqual(len([v for v in files if v.endswith(".key")]), 4)
        self.assertEqual(len([v for v in files if v.endswith(".log")]), 3)
        self.assertIn("DOMAIN_RANGE 51", files["crater-config.cfg"].read_text())
        with files["crater-summary.csv"].open(encoding="utf-8-sig") as src:
            self.assertEqual([r["status"] for r in csv.DictReader(src)], ["TRUE","FALSE","FALSE"])
        with files["crater-matches.csv"].open(encoding="utf-8-sig") as src:
            match, = csv.DictReader(src)
            self.assertEqual(match["left"], "左片.tiff")
            self.assertEqual(match["id_diameter_bin_px"], "P20px_1")
            self.assertEqual([float(match[n]) for n in ("map_x1","map_y1","map_x2","map_y2")], [70,76,80,76])
        self.assertFalse(any(name.startswith("input-") for name in files))
        self.assertTrue(all(path.read_bytes()==data for path,data in before.items()))
        self.script("MatchCrater", FAKE_MATCHER + "\n(out / name).write_text('broken')\n")
        bad = self.wait(self.start("matchcrater", IMAGES=self.ids[:2], DOMAIN_RANGE="51"))
        self.assertEqual(bad["status"], "failed")
        self.assertFalse(bad["outputs"])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_change_in_csv_invalidates_preview(self):
        body = dict(name="matchcrater",params=dict(IMAGES=self.ids[:2]))
        pre = self.jobs.preview(self.tid, body)
        self.csv[0].write_text(HEADER)
        with self.assertRaises(ConflictError):
            self.jobs.start(self.tid, {**body, "token":pre["token"]})


@unittest.skipUnless(os.getenv("PLANETARY_TEST_MATCHCRATER_EXAMPLE"), "可选本机 ShadowCam 两景样例")
class RealMatchCrater(CommandFixture):
    def test_real_matchcrater(self):
        root = Path(os.environ["PLANETARY_TEST_MATCHCRATER_EXAMPLE"])
        inputs = [root/"images"/(name+".tif") for name in ("M046527657SC","M046534678SC")]
        images, checksums = [], {}
        for image in inputs:
            for path in (image, root/"csv"/(image.stem+".csv")):
                checksums[path] = hashlib.sha256(path.read_bytes()).digest()
            self.service.catalog.import_path(self.tid,str(image))
            images.append(next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"] == str(image)))
        result = self.execute("matchcrater", IMAGES=images, OFFSET="4.1 6.6", VARIANCE="0.5 0.5", DOMAIN_RANGE="51")
        output = next(o for o in result["outputs"] if o["name"] == "crater-matches.csv")
        with Path(output["path"]).open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        self.assertGreater(len(rows),10)
        for row in rows:
            for side in ("1", "2"):
                x, y = float(row["x"+side+"_px"]), float(row["y"+side+"_px"])
                self.assertAlmostEqual(float(row["map_x"+side]), 21900+2.5*x)
                self.assertAlmostEqual(float(row["map_y"+side]), -17600-2.5*y)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).digest()==val for path,val in checksums.items()))
