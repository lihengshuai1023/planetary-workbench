"""Processing-stage hints are read-only. No production process or archive required."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.catalog import Catalog
from planetary_workbench.production import product_source
from planetary_workbench.production_catalog import inputs
from planetary_workbench.store import TaskStore
from test_pds4 import observation
from test_production import nac, shadow
from test_production_cdr import synthetic_cdr


class InputStages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = TaskStore(self.home / "db")
        self.task = self.store.create_task({"name": "分阶段选片"})["id"]
        self.catalog = Catalog(self.store)
        self.run = self.store.data_dir / "production" / self.task / ("b" * 32)

    def add(self, path):
        self.catalog.import_references(self.task, {path: attrs(path.stat())})
        return next(i["id"] for i in self.catalog.references(self.task) if i["path"] == str(path))

    def listed(self):
        return {item["id"]: item for item in inputs(self.store, self.task)}

    def test_labels_not_filename_or_identifier_alone(self):
        raw = shadow(self.home / "not-the-product-id.cub")
        derived = shadow(self.home / "M013142801SE.cub", raw=False)
        for path in (raw, derived):
            self.catalog.import_path(self.task, str(path))
        guess = self.home / "M111111111SE-camera.cub"
        guess.write_bytes(b"unknown")
        self.add(guess)
        original, scaled = nac(self.home / "a.img"), synthetic_cdr(self.home)
        for path in (original, scaled):
            self.catalog.read_label(self.task, self.add(path))
        with patch.object(Path, "open", side_effect=AssertionError("list must not open images")):
            rows = {item["path"]: item for item in self.listed().values()}
        for path, expected in ((raw, "raw"), (derived, "unknown"), (guess, "unknown"),
                               (original, "raw"), (scaled, "cdr")):
            with self.subTest(path=path):
                row = rows[str(path)]
                self.assertEqual(row["input_stage"], expected)
                self.assertEqual(row["mtime_ns"], str(path.stat().st_mtime_ns))
                self.assertEqual((row["source_run"], row["source_step"]), ("", ""))
                self.assertNotIn("metadata", row)
                self.assertFalse(row["selected"])

    def test_directory_label_read_is_opt_in_and_preserves_the_original_selection(self):
        folder = self.home / "原片"
        folder.mkdir()
        raw = nac(folder / "unlabelled.img")
        self.catalog.import_path(self.task, str(folder))
        (entry,) = self.listed().values()
        self.assertEqual(entry["input_stage"], "unknown")
        self.assertTrue(entry["can_read_label"])
        self.catalog.select_all(self.task, True)
        self.catalog.read_label(self.task, entry["id"])
        (updated,) = self.listed().values()
        self.assertNotIn("can_read_label", updated)
        self.assertEqual(updated["input_stage"], "raw")
        self.assertEqual(updated["path"], str(raw))
        self.assertTrue(updated["selected"])

    def test_nac_stage_needs_radiometry_and_complete_camera_tables(self):
        from test_cube_import import cube
        radiometry = "Group = Radiometry\nRadiometricType = AbsoluteRadiance\nEnd_Group\n"
        tables = ["InstrumentPointing", "InstrumentPosition", "BodyRotation", "SunPosition"]
        for name, extra, count, expected in (
            ("cal", radiometry, 0, "calibrated"),
            ("all", radiometry, 4, "camera"),
            ("none", "", 4, "unknown"),
            ("incomplete", radiometry, 3, "unknown"),
            ("duplicate", radiometry * 2, 4, "unknown"),
            ("mapped", radiometry + "Group = Mapping\nMapProjectionName = PolarStereographic\nEnd_Group\n", 4, "unknown"),
        ):
            with self.subTest(name=name):
                table = "".join(f"Object = Table\nName = {t}\nEnd_Object\n" for t in tables[:count])
                text = cube().split(b"End_Object\nObject = History")[0].decode("ascii")
                data = text + extra + "End_Object\n" + table + "End\n"
                path = self.home / (name + ".cub")
                path.write_bytes(data.encode("ascii").ljust(4096, b" ") + b"pixel")
                self.catalog.import_path(self.task, str(path))
                with patch.object(Path, "open", side_effect=AssertionError("list must not read pixels")):
                    item = next(v for v in self.listed().values() if v["path"] == str(path))
                self.assertEqual(item["input_stage"], expected)
                self.assertFalse(item.get("can_read_label"))
                self.assertFalse(item["selected"])
                self.assertEqual(item["source_run"], "")

    def test_xml_and_conflicting_metadata(self):
        for stem, level, expected in (("M013142801SE", "Raw", "raw"),
                                      ("M013142801SC", "Calibrated", "cdr")):
            path = self.home / (stem + ".cub")
            path.write_bytes(b"offline")
            path.with_suffix(".xml").write_text(observation(path).replace(">Raw<", f">{level}<"))
            key = self.add(path)
            self.assertEqual(self.listed()[key]["input_stage"], expected)
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.label_conflicts',json_array('target')) WHERE id=?", (key,))
            self.assertEqual(self.listed()[key]["input_stage"], "unknown")

    def test_registered_roles_survive_mixed_filenames_and_block_changed_files(self):
        for role, stage in (("calibrate", "calibrated"), ("cdr", "calibrated"), ("camera", "camera"),
                            ("ortho", "ortho"), ("mosaic", "mosaic"), ("geometry", "unknown")):
            step = role + "-01"
            path = self.run / "results" / step / ("raw.tif" if role in ("ortho", "mosaic", "geometry") else "raw.cub")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"mock")
            key = self.add(path)
            source = product_source(self.run.name, {"revision": 1}, {"id": step, "kind": role}, {})
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.production_source',json(?)) WHERE id=?",
                           (json.dumps(source), key))
            row = self.listed()[key]
            self.assertEqual((row["input_stage"], row["source_run"], row["source_step"]),
                             (stage, self.run.name, step))
            path.write_bytes(b"new file")
            self.catalog.check(self.task, [key])
            row = self.listed()[key]
            self.assertEqual((row["input_stage"], row["source_run"], row["source_step"]), ("unknown", "", ""))

    def test_non_ortho_before_header_and_disagreement_after_header(self):
        for role in ("dem", "geometry"):
            path = self.run / "results" / role / "projection.tif"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"test")
            key = self.add(path)
            source = product_source(self.run.name, {"revision": 1}, {"id": role, "kind": role}, {})
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.production_source',json(?)) WHERE id=?",
                           (json.dumps(source), key))
            self.assertEqual(self.listed()[key]["workbench_product"], role)
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.raster_metadata.workbench_product','count') WHERE id=?",
                           (key,))
            row = self.listed()[key]
            self.assertEqual(row["workbench_product"], "count")
            self.assertEqual((row["input_stage"], row["source_run"]), ("unknown", ""))

    def test_delivery_roles_and_mosaic_filter_use_the_same_evidence(self):
        from planetary_workbench.raster_metadata import non_ortho
        cases = [
            ({"workbench_role":"product", "height_reference":"sphere_1737400"}, True),
            ({"workbench_role":"count"}, True),
            ({"workbench_role":"issue_bits"}, True),
            ({"workbench_role":"gap_id"}, True),
            ({"workbench_product":"ortho", "workbench_role":"contributors"}, True),
            ({"workbench_role":"product"}, False),
            ({"workbench_product":"mosaic", "workbench_role":"product"}, False),
            ({}, False),
        ]
        ids = []
        for n, (header, blocked) in enumerate(cases):
            path = self.home / (str(n)+".TIFF")
            path.write_bytes(b"fixture")
            key = self.add(path)
            ids.append(key)
            self.assertEqual(non_ortho(header), blocked)
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.raster_metadata',json(?)) WHERE id=?",
                           (json.dumps(header), key))
        self.add(shadow(self.home / "image.cub"))
        self.assertEqual(inputs(self.store, self.task, selected_tiffs_only=True), [])
        self.catalog.select_all(self.task, True)
        with patch.object(Path, "open", side_effect=AssertionError("must not read TIFF values")):
            rows = self.listed()
            filtered = inputs(self.store, self.task, selected_tiffs_only=True)
        self.assertEqual(filtered, [rows[k] for k in ids])
        for key, (_, blocked) in zip(ids, cases):
            self.assertEqual(bool(rows[key].get("non_ortho")), blocked)
            if blocked:
                self.assertEqual(rows[key]["input_stage"], "unknown")

    def test_legacy_receipt_and_input_version(self):
        original = shadow(self.home / "source.cub")
        ref = self.add(original)  # Batch imports have no extracted label.
        product = self.run / "results" / "calibrate-01" / "product.cub"
        product.parent.mkdir(parents=True)
        product.write_bytes(b"calibrated")
        result = self.add(product)
        spec = dict(id=product.parent.name, kind="calibrate", index=0)
        snapshot = dict(task_id=self.task, revision=1, steps=[spec],
                        images=[dict(id=ref, level="edr", path=str(original), attrs=attrs(original.stat()))])
        state = dict(id=self.run.name, task_id=self.task, revision=1, count=1, hash=fingerprint(snapshot),
                     completed=[dict(**spec, files=[dict(role="product", name=product.name, attrs=attrs(product.stat()))])])
        atomic_json(self.run / "snapshot.json", snapshot)
        atomic_json(self.run / "state.json", state)
        rows = self.listed()
        self.assertEqual(rows[result]["input_stage"], "calibrated")
        self.assertEqual(rows[result]["source_step"], "calibrate-01")
        self.assertNotIn("inferred_source", rows[result])
        self.assertEqual(rows[ref]["input_stage"], "raw")
        self.assertNotIn("production_source", self.catalog.detail(self.task, result)["metadata"])
        original.write_bytes(b"other")
        self.assertEqual(self.add(original), ref)
        self.assertEqual(self.listed()[ref]["input_stage"], "unknown")
        atomic_json(self.run / "state.json", dict(state, hash="x"))
        self.assertEqual(self.listed()[result]["input_stage"], "unknown")

