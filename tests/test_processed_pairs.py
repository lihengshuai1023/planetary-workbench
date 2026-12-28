"""在临时库构造原始、定标和相机三个级别。无网络、GDAL 或实算。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.camera_sampling import grid_points
from planetary_workbench.domain import ConflictError, MOON_CRS, ValidationError
from planetary_workbench.production import digest
from planetary_workbench.production_inputs import describe_camera, reference
from planetary_workbench.production_plan import build_steps
from planetary_workbench.service import WorkbenchService
from test_production import shadow
from test_shapefiles import AVAILABLE
from test_stereo_pairs import rows


def cube(path, index, kind, *, window=False):
    pid = f"M01314280{index+1}SE"
    shadow(path, pid, raw=kind=="raw")
    data = path.read_bytes()
    pvl = data[:4096].rstrip().replace(b"2023-01-04", f"2023-01-0{index+4}".encode())
    if kind == "camera":
        tables = "".join(f"Object = Table\nName = {n}\nEnd_Object\n"
                         for n in ("InstrumentPointing", "InstrumentPosition", "BodyRotation", "SunPosition"))
        pvl = pvl[:-3] + tables.encode() + b"End"
    if window:
        pvl = pvl.replace(b"Group = Archive", b"Group = AlphaCube\nAlphaLines = 20\nEnd_Group\nGroup = Archive")
    path.write_bytes((pvl+b"\n").ljust(4096, b" ") + data[4096:])
    return path


@unittest.skipUnless(AVAILABLE, "需要投影和几何依赖")
class ProcessedPairs(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = WorkbenchService(self.root / "库")
        self.tid = self.service.store.create_task(dict(name="两景三级"))["id"]
        self.catalog = self.service.catalog
        self.enterContext(patch("planetary_workbench.online_search.metadata_request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch.object(self.service.production, "_launch", side_effect=AssertionError("禁止实算")))
        for i in range(2):
            file = cube(self.root / f"M01314280{i+1}SE.cub", i, "raw")
            self.catalog.import_path(self.tid, str(file))
        self.raw = [r["id"] for r in self.catalog.list(self.tid)]

    def publish(self, ids, mode, *, window=False, wrong=False, adjusted=False, sampled=False):
        images = []
        for key in ids:
            row = self.catalog.detail(self.tid, key)
            images.append({**reference(row), **describe_camera(Path(row["path"]), declared=True)})
        steps = build_steps(mode, images)
        run = self.service.store.data_dir / "production" / self.tid / (("1" if mode == "calibrate" else "2") * 32)
        run.mkdir(parents=True)
        snap = dict(task_id=self.tid, revision=1, options=dict(mode=mode), images=images, steps=steps)
        atomic_json(run / "snapshot.json", snap)
        state = dict(id=run.name, task_id=self.tid, revision=1, hash=fingerprint(snap), count=len(steps),
                     input_hashes={img["id"]:digest(Path(img["path"])) for img in images}, completed=[])
        results = []
        for i, step in enumerate(steps):
            folder = run / "results" / step["id"]
            folder.mkdir(parents=True)
            suffix = "calibrated" if mode == "calibrate" else "camera"
            out = cube(folder / f"{images[i]['product_id']}-{suffix}.cub", i+int(wrong), mode, window=window)
            file = dict(role="product", name=out.name, size=out.stat().st_size, attrs=attrs(out.stat()), sha256=digest(out))
            result = dict(raster=dict(width=3072, height=8, valid_pixels=8),
                          label_sha256=describe_camera(out, declared=True)["label_sha256"])
            if adjusted:
                result.update(camera_method="asp_translation")
            if sampled:
                result["sampling"] = dict(status="measured",points=[
                    dict(sample=x,line=y,longitude=x/100000,latitude=y/1000) for x,y in grid_points(3072,8)])
            report = dict(id=step["id"], kind=mode, label=step["label"], files=[file],
                          inputs=state["input_hashes"], parents={}, plan_hash=state["hash"], result=result)
            atomic_json(folder / "step.json", report)
            state["completed"].append(report)
            results.append(self.service.production._register_product(run, snap, report)["product_id"])
        atomic_json(run / "state.json", state)
        return results

    def search(self, *, wrong_date=False):
        candidates = [dict(row, identifier=f"M01314280{i+1}SE", start_time=f"2023-01-0{i+4+int(wrong_date)}T01:54:42Z")
                      for i, row in enumerate(rows()[::2])]
        fake = [dict(dataset="luna_shadowcam_pds", data=candidates, total_count=2)]
        with patch("planetary_workbench.online_search.fetch", return_value=(fake, "fixture")):
            return self.service.searches.search(self.tid, dict(source="shadowcam", text="M01314", use_region=False))["id"]

    def review(self, **body):
        return self.service.pairs.run(self.tid, dict(source="local", **body))

    def test_pick_camera_and_preserve_stage_and_version(self):
        calibrated = self.publish(self.raw, "calibrate")
        cameras = self.publish(calibrated, "camera", sampled=True)
        sid = self.search()
        result = self.review(search_id=sid)
        self.assertEqual((result["read"],result["usable"],result["matched"]), (6,2,1))
        self.assertEqual(result["stage_counts"], {"camera":2})
        pair = result["items"][0]
        for side,key in zip(("left","right"), cameras, strict=True):
            row = self.catalog.detail(self.tid,key)
            self.assertEqual(pair[side]["id"],key)
            self.assertEqual(pair[side]["file_version"],dict(path=row["path"],size=row["size"],mtime_ns=str(row["mtime_ns"])))
            self.assertTrue(pair[side]["sampled_outline"])
        for stage, ids in [("camera", cameras), ("calibrated",calibrated), ("raw",self.raw)]:
            # 整个处理输入不变，按级别筛选。处理成果可独立使用已保存的检索。
            scope = cameras + self.raw + calibrated
            data = self.review(input_ids=scope,input_stage=stage,search_id=sid if stage=="raw" else None)
            self.assertEqual(data["input_ids"],scope)
            self.assertEqual((data["stage_counts"], data["read"]), ({stage:2},2))
            self.assertEqual([data["items"][0][k]["id"] for k in ("left","right")],ids)
        self.catalog.select_all(self.tid, True)
        self.assertEqual(self.review(selected=True,selected_ids=scope,input_stage="camera")["read"],2)
        with self.assertRaises(ConflictError):
            self.review(selected=True,selected_ids=cameras,input_stage="camera")
        with self.assertRaises(ValidationError):
            self.review(input_stage="anything")
        with self.assertRaises(ValidationError):
            self.service.pairs.run(self.tid,dict(source="online", search_id=sid, input_stage="camera"))

    def test_no_original_outline_for_wrong_time_or_stale_inputs(self):
        calibrated = self.publish(self.raw, "calibrate")
        cameras = self.publish(calibrated, "camera")
        self.search(wrong_date=True)
        self.assertEqual(self.review(input_ids=cameras)["skipped"], {"缺少足迹":2})
        self.search()
        self.assertEqual(self.review(input_ids=cameras)["matched"], 1)
        Path(self.catalog.detail(self.tid,self.raw[0])["path"]).write_bytes(b"changed")
        result = self.review(input_ids=cameras)
        self.assertEqual((result["matched"],result["usable"]), (0,1))
        self.assertIn("失效",str(result["skipped"]))

    def test_local_only_frozen_ancestry_and_changed_metadata(self):
        from shapely.geometry import box, mapping
        ids = []
        original_cube = cube
        def example(path, index, kind, **options):
            original_cube(path, index, kind, **options)
            path.write_bytes(path.read_bytes().replace(f"M01314280{index+1}SE".encode(), path.stem.split("-")[0].encode()))
            return path
        with patch(__name__+".cube", side_effect=example):
            for i,pid in enumerate(("M103345560SE","M103352818SE")):
                raw = cube(self.root/(pid+".cub"),i,"raw")
                meta = dict(product_id=pid,observed_at=describe_camera(raw)["start"],resolution_m=1.5,
                            sub_spacecraft_latitude=0,sub_spacecraft_longitude=i-.5,spacecraft_altitude_m=100000,
                            footprint=mapping(box(-.02,-.02,.02,.02)),coordinate_system=MOON_CRS)
                sidecar = Path(str(raw)+".meta.json")
                sidecar.write_text(json.dumps(meta))
                self.catalog.import_path(self.tid, str(raw))
                ids.append(next(r["id"] for r in self.catalog.list(self.tid) if r["path"]==str(raw)))
            calibrated = self.publish(ids,"calibrate")
            cameras = self.publish(calibrated,"camera")
        pair = self.review(input_ids=cameras,filters={"min_angle":1})["items"][0]
        self.assertEqual(pair["left"]["product"],"M103345560SE")
        self.assertEqual(pair["left"]["scene"],"M103345560S")
        self.assertTrue(pair["left"]["file_version"]["path"].endswith("/M103345560SE-camera.cub"))
        sidecar.write_text("{}")
        result = self.review(input_ids=cameras)
        self.assertEqual(result["usable"],1)
        self.assertIn("上游输入的伴随元数据已变化",str(result["skipped"]))

    def test_reject_wrong_product(self):
        ids = self.publish(self.raw, "calibrate", wrong=True)
        result = self.review(input_ids=ids, search_id=self.search())
        self.assertIn("时刻或尺寸",str(result["skipped"]))
        self.assertEqual(result["usable"],0)

    def test_crop_or_external_adjustment_cannot_inherit_geometry(self):
        ids = self.publish(self.raw, "calibrate", window=True)
        cameras = self.publish(ids, "camera",adjusted=True)
        sid = self.search()
        for requested, reason in [(ids, "裁片"),(cameras,"改正相机")]:
            result = self.review(input_ids=requested, search_id=sid)
            self.assertEqual(result["usable"],0)
            self.assertIn(reason,str(result["skipped"]))
