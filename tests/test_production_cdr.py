"""NAC CDR 输入的位深、I/F 缩放、特殊值、相机元数据和独立转换。"""

import hashlib
import os
import struct
import tempfile
import unittest
from pathlib import Path

from test_production import wait_for

from planetary_workbench.domain import ValidationError
from planetary_workbench.nac_cdr import camera_label
from planetary_workbench.production_inputs import describe_camera
from planetary_workbench.production_plan import build_steps
from planetary_workbench.service import WorkbenchService

PREFIX = os.environ.get("PLANETARY_TEST_ISIS_PREFIX")
DATA = os.environ.get("PLANETARY_TEST_ISISDATA")


def synthetic_cdr(root, *, reserved=False):
    width = 2532
    pixels = [-32768, -32767, -32766, -32765, -32764, -20, 0, 32767] + [500] * (width * 10 - 8)
    if reserved:
        pixels[7] = -32757
    raw = struct.pack(f"<{len(pixels)}h", *pixels)
    label = f"""PDS_VERSION_ID = PDS3
RECORD_TYPE = FIXED_LENGTH
RECORD_BYTES = 2532
FILE_RECORDS = 22
^IMAGE = 3
DATA_SET_ID = "LRO-L-LROC-3-CDR-V1.0"
ORIGINAL_PRODUCT_ID = synthetic
PRODUCT_ID = M117027072RC
MISSION_NAME = "LUNAR RECONNAISSANCE ORBITER"
INSTRUMENT_HOST_ID = LRO
INSTRUMENT_ID = LROC
PRODUCT_TYPE = CDR
TARGET_NAME = MOON
LRO:PREROLL_TIME = 2010-01-01T23:16:44.983
START_TIME = 2010-01-01T23:16:45.646
STOP_TIME = 2010-01-01T23:16:45.652
LRO:SPACECRAFT_CLOCK_PREROLL_COUNT = "1/284080604:62259"
SPACECRAFT_CLOCK_START_COUNT = "1/284080605:40189"
SPACECRAFT_CLOCK_STOP_COUNT = "1/284080605:40582"
FRAME_ID = RIGHT
LRO:TEMPERATURE_SCS = 0.6 <degC>
LRO:TEMPERATURE_FPA = 17.9 <degC>
LRO:TEMPERATURE_FPGA = -12.5 <degC>
LRO:TEMPERATURE_TELESCOPE = 4.7 <degC>
LRO:TEMPERATURE_SCS_RAW = 2916
LRO:TEMPERATURE_FPA_RAW = 2107
LRO:TEMPERATURE_FPGA_RAW = 3426
LRO:TEMPERATURE_TELESCOPE_RAW = 2729
CROSSTRACK_SUMMING = 2
BANDWIDTH = 300 <nm>
CENTER_FILTER_WAVELENGTH = 600 <nm>
LINE_EXPOSURE_DURATION = 0.644800 <ms>
OBJECT = IMAGE
  LINES = 10
  LINE_SAMPLES = 2532
  SAMPLE_BITS = 16
  SAMPLE_TYPE = LSB_INTEGER
  SCALING_FACTOR = 3.05185094759972e-05
  VALID_MINIMUM = -32752
  NULL = -32768
  LOW_REPR_SATURATION = -32767
  LOW_INSTR_SATURATION = -32766
  HIGH_INSTR_SATURATION = -32765
  HIGH_REPR_SATURATION = -32764
  UNIT = "Scaled I/F"
  MD5_CHECKSUM = "{hashlib.md5(raw, usedforsecurity=False).hexdigest()}"
END_OBJECT = IMAGE
END
"""
    path = root / "fixture.IMG"
    path.write_bytes(label.encode().ljust(5064, b" ") + raw)
    return path


class CdrInputs(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.path = synthetic_cdr(self.root)

    def test_cdr_skips_calibration_and_maps_camera_fields(self):
        info = describe_camera(self.path)
        self.assertEqual((info["sensor"], info["level"], info["unit"]), ("nac", "cdr", "iof"))
        self.assertEqual(info["pixel_offset"], 5064)
        label = camera_label(info["cdr"])
        self.assertIn("NaifFrameCode = -85610", label)
        self.assertIn("SpatialSumming = 2", label)
        self.assertIn("SpacecraftClockStartCount = 1/284080605:40189", label)
        self.assertNotIn("OriginalLabel", label)
        steps = build_steps("geometry", [info])
        self.assertEqual([s["kind"] for s in steps], ["cdr", "camera", "geometry"])
        self.assertEqual(steps[0]["tools"], ["pds2isis", "editlab", "python"])
        self.assertEqual(steps[1]["dependencies"], ["cdr-01"])
        self.path.write_bytes(self.path.read_bytes().replace(b"072RC", b"072LC").replace(b"RIGHT", b"LEFT "))
        self.assertIn("NaifFrameCode = -85600", camera_label(describe_camera(self.path)["cdr"]))

    def test_unrecognized_encoding_or_geometry_rejected(self):
        contents = self.path.read_bytes()
        for old, new in [
            (b"3.051850", b"3.151850"),
            (b"LSB_INTEGER", b"MSB_INTEGER"),
            (b"072RC", b"072RE"),
            (b"RIGHT", b"LEFT "),
            (b"Scaled I/F", b"Reflectan."),
            (b"SUMMING = 2", b"SUMMING = 1"),
            (b"-32768", b"-32760"),
            (b"0.644800", b"0.000000"),
            (b"1/284080605", b"1/$BAD_NAME"),
        ]:
            with self.subTest(old=old), self.assertRaises(ValidationError):
                self.path.write_bytes(contents.replace(old, new))
                describe_camera(self.path)

    @unittest.skipUnless(PREFIX and DATA, "需要包含 pds2isis 和 editlab 的科研解释器、ISISDATA")
    def test_actual_isis_pixel_conversion_and_integrity_guard(self):
        for reserved in (False, True):
            with self.subTest(reserved=reserved):
                path = synthetic_cdr(self.root, reserved=reserved)
                service = WorkbenchService(self.root / str(reserved))
                service.dependencies.configure({"prefix": PREFIX, "isisdata": DATA})
                tid = service.store.create_task({"name": "CDR 转换验收"})["id"]
                service.catalog.import_path(tid, str(path))
                key = service.catalog.references(tid)[0]["id"]
                opts = {"mode": "calibrate", "image_ids": [key]}
                jobs = service.production
                plan = jobs.plan(tid, opts)
                rid = jobs.start(tid, {"options": opts, "hash": plan["hash"]})["id"]
                state = wait_for(jobs, tid, rid, timeout=30)
                if reserved:
                    self.assertEqual(state["status"], "failed")
                    self.assertIn("特殊像元", state["error"])
                    self.assertFalse(state["completed"])
                    continue
                self.assertEqual(state["status"], "succeeded", state["error"])
                result = state["completed"][0]["result"]
                self.assertEqual(result["unit"], "iof")
                stats = result["raster"]
                self.assertEqual(stats["valid_pixels"], 25315)
                self.assertAlmostEqual(stats["cdr_scale_checked"], 1 / 32767)
                self.assertAlmostEqual(stats["max"], 1)
                self.assertAlmostEqual(stats["min"], -20 / 32767)
                quality = jobs.quality(tid, rid, "cdr-01")
                self.assertEqual(sum(quality["special"].values()), 5)
                self.assertEqual(quality["unit"], "iof")
                self.assertEqual(stats["sensor_quality"]["special"], quality["special"])
                self.assertFalse(jobs.register(tid, rid, "cdr-01")["errors"])
                file = Path(state["directory"]) / "cdr-01" / "sensor-quality.json"
                file.write_text("{}")
                with self.assertRaisesRegex(ValidationError, "sensor-quality"):
                    jobs.quality(tid, rid, "cdr-01")
