"""Synthetic observations exercise label-only import and existing catalog consumers."""

import csv
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.archive_files import MAX_LABEL, attrs
from planetary_workbench.catalog import Catalog
from planetary_workbench.data_inventory import DataInventory
from planetary_workbench.domain import MOON_CRS, ValidationError
from planetary_workbench.filechecks import inspect_reference
from planetary_workbench.labels import merge_label, read_label, read_pvl_label
from planetary_workbench.pds4 import CORE, GEOM, Observation
from planetary_workbench.production_inputs import describe_camera
from planetary_workbench.production_plan import _images
from planetary_workbench.store import TaskStore
from test_production import shadow

CORNERS = [(344, -84), (345, -84), (345, -83), (344, -83)]


def vertex(lon, lat, location=""):
    return f'''<g:Pixel_Intercept>{location}
        <g:pixel_latitude unit="deg">{lat}</g:pixel_latitude>
        <g:pixel_longitude unit="deg">{lon}</g:pixel_longitude>
    </g:Pixel_Intercept>'''


def area(name, size, lines=32):
    return f'''<File_Area_Observational>
    <File>
      <file_name>{name}</file_name><file_size unit="byte">{size}</file_size>
      <md5_checksum>{"a"*32}</md5_checksum>
    </File>
    <Array_2D_Image>
      <Element_Array><data_type>UnsignedLSB2</data_type></Element_Array>
      <Axis_Array><axis_name>Line</axis_name><elements>{lines}</elements></Axis_Array>
      <Axis_Array><axis_name>Sample</axis_name><elements>12</elements></Axis_Array>
    </Array_2D_Image>
    </File_Area_Observational>'''


def observation(image, corners=CORNERS, more=""):
    footprint = ""
    if corners:
        points = "".join(vertex(x,y) for x,y in corners)
        footprint = f"<g:Footprint_Vertices>{points}</g:Footprint_Vertices>"
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<Product_Observational xmlns="{CORE}" xmlns:g="{GEOM}"
    xmlns:m="http://www.kari.re.kr/kpds/mission/kplo/v1" xmlns:x="urn:custom">
  <Identification_Area>
    <logical_identifier>urn:nasa:pds:example:images:scene</logical_identifier>
    <version_id>1.0</version_id><title>Lunar scene</title>
    <product_class>Product_Observational</product_class>
  </Identification_Area>
  <Observation_Area>
    <Time_Coordinates><start_date_time>2023-01-03T00:00:00Z</start_date_time>
      <stop_date_time>2023-01-03T00:00:03Z</stop_date_time></Time_Coordinates>
    <Primary_Result_Summary><processing_level>Raw</processing_level></Primary_Result_Summary>
    <Investigation_Area><name>KPLO</name></Investigation_Area>
    <Observing_System><Observing_System_Component>
      <name>ShadowCam</name><type>Instrument</type>
    </Observing_System_Component></Observing_System>
    <Target_Identification><name>Moon</name></Target_Identification>
    <Mission_Area><m:KPLO_Parameters>
      <m:orbit_number>301</m:orbit_number><m:dqi_corruption_detected>true</m:dqi_corruption_detected>
      <x:product_id>wrong</x:product_id><x:custom unit="km">1</x:custom>
      <x:custom unit="m">2</x:custom>
    </m:KPLO_Parameters></Mission_Area>
    <Discipline_Area><g:Geometry><g:Geometry_Orbiter>
      <g:coordinate_system_type>Planetocentric</g:coordinate_system_type>
      <g:horizontal_pixel_footprint unit="m">1.6</g:horizontal_pixel_footprint>
      <g:vertical_pixel_footprint unit="km">0.00175</g:vertical_pixel_footprint>
      <g:spacecraft_target_subspacecraft_distance unit="km">108</g:spacecraft_target_subspacecraft_distance>
      <g:spacecraft_target_center_distance unit="km">1845</g:spacecraft_target_center_distance>
      <g:subspacecraft_latitude unit="deg">-83</g:subspacecraft_latitude>
      <g:subsolar_longitude unit="deg">270</g:subsolar_longitude>
      <g:incidence_angle unit="deg">87</g:incidence_angle>
      <g:emission_angle unit="rad">0</g:emission_angle>
      <g:phase_angle unit="deg">85</g:phase_angle>
      <x:phase_angle unit="deg">1</x:phase_angle>
      {vertex(344.5, -83.5, '<g:reference_pixel_location>Center</g:reference_pixel_location>')}
      {footprint}
    </g:Geometry_Orbiter></g:Geometry></Discipline_Area>
  </Observation_Area>
  {area(image.name, image.stat().st_size)}{more}
</Product_Observational>'''


class Observations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.data = self.home / "images"
        self.data.mkdir()
        self.image = self.data / "M013142801SE.cub"
        self.image.write_bytes(b"binary")
        self.xml = self.image.with_suffix(".xml")
        self.text = observation(self.image)
        self.xml.write_text(self.text)
        self.store = TaskStore(self.home / "isolated")
        self.catalog = Catalog(self.store)
        self.task = self.store.create_task({"name": "PDS4"})["id"]

    def load(self, path=None):
        result = self.catalog.import_path(self.task, str(path or self.data))
        self.assertFalse(result["errors"], result)
        return result

    def test_only_reads_xml_and_preserves_structure_provenance_and_units(self):
        with patch.object(Path, "open", side_effect=AssertionError("影像不应打开")):
            self.assertEqual(self.load()["pds4"], 1)
        page = self.catalog.page(self.task, query="ShadowCam")
        self.assertEqual(page["total"], 1)
        self.assertEqual(self.catalog.page(self.task, query="urn:nasa:pds:")["matched"], 1)
        product = page["items"][0]
        self.assertNotIn("raw_label", product["metadata"]["label_metadata"])
        self.assertNotIn("pds4", product["metadata"]["label_metadata"])
        self.assertNotIn("pds4", self.catalog.list(self.task)[0]["metadata"]["label_metadata"])
        meta = self.catalog.detail(self.task, product["id"])["metadata"]
        label = meta["label_metadata"]
        self.assertEqual(label["format"], "pds4")
        self.assertEqual(label["raw_label"], self.text)
        self.assertEqual(label["sha256"], hashlib.sha256(self.xml.read_bytes()).hexdigest())
        self.assertEqual(label["pds4"]["md5_checksum"], "a"*32)
        self.assertEqual(meta["checksum_status"], "not_computed")
        self.assertEqual(label["field_sources"]["samples"], [
            "/Product_Observational/File_Area_Observational/Array_2D_Image/Axis_Array[2]/elements"])
        def custom(node):
            if node["name"] == "{urn:custom}custom":
                yield (node["text"],node["attributes"]["unit"])
            for child in node.get("children", []):
                yield from custom(child)
        self.assertEqual(list(custom(label["pds4"]["tree"])), [("1", "km"), ("2", "m")])
        expected = {"mission":"KPLO", "product_id":self.image.stem, "instrument":"ShadowCam",
                    "level":"EDR", "target":"Moon", "orbit_number":"301", "version_id":"1.0",
                    "observed_at":"2023-01-03T00:00:00Z", "stop_time":"2023-01-03T00:00:03Z",
                    "samples":12, "lines":32, "bands":1, "sample_bits":16, "resolution_m":1.75,
                    "phase_deg":85, "emission_deg":0, "incidence_deg":87,
                    "center_latitude":-83.5, "center_longitude":-15.5, "sub_spacecraft_latitude":-83,
                    "sub_solar_longitude":-90, "spacecraft_altitude_m":108000,
                    "target_center_distance_m":1845000, "coordinate_system":MOON_CRS}
        for key, value in expected.items():
            self.assertEqual(meta[key], value, key)
            self.assertIn(key, label["field_sources"])
        self.assertTrue(any("dqi_corruption_detected" in w for w in label["warnings"]))
        self.assertFalse(product["selected"])
        self.catalog.select_one(self.task,product["id"],True)
        geometry = self.catalog.footprints(self.task)[0]["metadata"]["footprint"]
        self.assertEqual(geometry["coordinates"][0][0], [-16,-84])
        self.assertEqual(self.catalog.read_label(self.task, product["id"])["metadata"], meta)
        self.assertEqual(self.load()["unchanged"], 1)
        row = next(csv.DictReader(io.StringIO(self.catalog.export_csv(self.task).decode("utf-8-sig"))))
        self.assertEqual(row["label_format"], "pds4")
        self.assertEqual(row["logical_identifier"], meta["logical_identifier"])
        self.assertEqual(float(row["center_latitude"]), -83.5)
        self.assertEqual(json.loads(row["footprint_geojson"]), geometry)

    def test_explicit_non_matching_name_and_multiple_file_areas(self):
        other = self.data / "another.IMG"
        other.write_bytes(b"1234")
        self.xml = self.xml.rename(self.data / "bundle.XML")
        self.xml.write_text(observation(self.image, more=area(other.name,4,99)))
        self.assertEqual(self.load(self.xml)["pds4"], 2)
        products = self.catalog.list(self.task)
        records = {Path(p["path"]).name:p for p in products}
        self.assertEqual(records[other.name]["metadata"]["lines"], 99)
        self.assertEqual(records[self.image.name]["metadata"]["lines"], 32)
        self.assertEqual(self.load()["unchanged"], 2)
        inventory = DataInventory(self.store)
        with patch.dict(os.environ, ISISDATA=""):
            inventory.refresh()
        self.assertEqual(inventory.page(category="标签")["matched"], 1)
        record = self.catalog.read_label(self.task, records[other.name]["id"])
        self.assertEqual(inspect_reference(record,True)["status"], "attributes_match")
        self.xml.write_text("modified")
        self.assertEqual(inspect_reference(record,True)["status"], "metadata_changed")
        with self.assertRaises(ValidationError):
            self.catalog.read_label(self.task, record["id"])
        self.assertTrue(self.catalog.import_path(self.task,str(other))["errors"])
        self.assertEqual(record, self.catalog.detail(self.task,record["id"]))

    def test_file_name_padding_must_not_redirect_to_another_local_image(self):
        image = self.data / """月影 10% '甲' "乙".img"""
        image.write_bytes(b"plain")
        label = image.with_suffix(".xml")
        for padded in ("  " + image.name, image.name + " "):
            with self.subTest(name=padded):
                other = self.data / padded
                other.write_bytes(b"other")
                label.write_text(observation(other))
                for source in (label, image):
                    result = self.catalog.import_path(self.task, str(source))
                    self.assertTrue(result["errors"])
                    self.assertEqual(result["linked"], 0)
                self.assertEqual(self.catalog.list(self.task), [])
        # 普通排版空白没有对应实际文件，保留既有标签读取能力。
        label.write_text(observation(image).replace(image.name, "\n    " + image.name + "\n"))
        self.assertEqual(self.load(label)["pds4"], 1)
        self.assertEqual(self.load(image)["unchanged"], 1)
        self.assertEqual(self.catalog.list(self.task)[0]["path"], str(image))
        # 直接选择独立文件仍按其完整名称登记，不附会上述相邻影像的标签。
        plain = self.data / ("  " + image.name)
        self.assertEqual(self.load(plain)["pds4"], 0)
        self.assertEqual(self.catalog.page(self.task, str(plain))["items"][0]["path"], str(plain))

    def test_download_import_sidecar_conflict_and_priority(self):
        Path(str(self.image)+".meta.json").write_text(json.dumps({
            "instrument":"USER","resolution_m":0.5, "coordinate_system":MOON_CRS,
            "footprint":{"type":"Polygon","coordinates":[[[1,2],[2,2],[2,3],[1,2]]]}}))
        result = self.catalog.import_references(self.task, {self.image:attrs(self.image.stat())})
        self.assertEqual(result["pds4"], 1, result)
        record = self.catalog.list(self.task)[0]
        self.assertFalse(record["selected"])
        meta = record["metadata"]
        self.assertEqual(meta["instrument"], "USER")
        self.assertEqual(meta["resolution_m"], 0.5)
        self.assertEqual(meta["footprint"]["coordinates"][0][0], [1,2])
        self.assertEqual(meta["label_metadata"]["fields"]["instrument"], "ShadowCam")
        self.assertEqual(set(meta["label_conflicts"]), {"instrument", "resolution_m", "footprint"})

    def test_xml_cannot_replace_real_embedded_camera_label(self):
        shadow(self.image)
        self.xml.write_text(observation(self.image, corners=None))
        self.load(self.image)
        meta = self.catalog.list(self.task)[0]["metadata"]
        self.assertNotIn("footprint", meta)
        self.assertEqual(describe_camera(self.image)["instrument"], "SHADOWCAM")
        full = self.catalog.detail(self.task, self.catalog.list(self.task)[0]["id"])["metadata"]
        combined = merge_label(full, read_pvl_label(self.image), self.image)
        self.assertEqual(combined["label_metadata"]["format"], "pds4")
        self.assertEqual(combined["embedded_label"]["format"], "isis_pvl")
        self.assertIn("lines", combined["label_conflicts"])
        self.assertEqual(merge_label(combined, read_label(self.image), self.image), combined)

    def _shadowcam_cdr(self, embedded_id="M013142801SE"):
        image = shadow(self.data / "M013142801SC.cub", product=embedded_id, raw=False)
        xml = (observation(image).replace(">Raw<", ">Calibrated<")
               .replace("UnsignedLSB2", "IEEE754LSBSingle")
               .replace(">12</elements>", ">3072</elements>").replace(">32</elements>", ">8</elements>")
               .replace("2023-01-03T00:00:00Z", "2023-01-04T01:54:42.100350Z")
               .replace("2023-01-03T00:00:03Z", "2023-01-04T01:55:05.847371Z"))
        image.with_suffix(".xml").write_text(xml)
        return image

    def test_shadowcam_cdr_camera_diagnosis_preserves_same_scene_edr_identifier(self):
        image = self._shadowcam_cdr()
        result = self.catalog.import_references(self.task, {image: attrs(image.stat())})
        self.assertEqual(result["pds4"], 1, result)
        key = self.catalog.list(self.task)[0]["id"]
        environment = {"auxiliary": [{"name": "ISISDATA", "path": None}], "selected_prefix": None, "packages": []}
        report = {"source_label": read_pvl_label(image), "status": "failed"}
        with patch("planetary_workbench.camera_diagnostic.diagnose", return_value=report):
            meta = self.catalog.camera_diagnostic(self.task, key, environment)["metadata"]
        self.assertEqual(meta["label_conflicts"], [])
        self.assertEqual(meta["product_id"], "M013142801SC")
        self.assertEqual(meta["embedded_label"]["fields"]["product_id"], "M013142801SE")
        old = dict(meta, label_conflicts=["product_id"], metadata_status="label_conflict_unverified")
        self.assertEqual(merge_label(old, read_pvl_label(image), image), meta)
        self.assertEqual(merge_label(meta, read_label(image), image), meta)
        opts = {"mode": "camera", "image_ids": [key]}
        with self.assertRaisesRegex(ValidationError, "请确认该 ShadowCam"):
            _images({"id": self.task}, self.catalog, opts, None)
        opts["confirm_calibrated"] = True
        selected, = _images({"id": self.task}, self.catalog, opts, None)
        self.assertEqual(selected["level"], "calibrated")

    def test_shadowcam_cdr_rejects_different_scene_and_unrelated_identifiers(self):
        image = self._shadowcam_cdr("M013142802SE")
        xml, pvl = read_label(image), read_pvl_label(image)
        metadata = merge_label({}, xml, image)
        self.assertEqual(merge_label(metadata, pvl, image)["label_conflicts"], ["product_id"])
        pvl = read_pvl_label(self._shadowcam_cdr())
        for change in ({"instrument": "NACL"}, {"pixel_type": "UnsignedByte"}, {"samples": 3144}):
            with self.subTest(change=change):
                other = dict(pvl, fields=pvl["fields"] | change)
                self.assertIn("product_id", merge_label(metadata, other, image)["label_conflicts"])
        raw = dict(xml, fields=xml["fields"] | {"level": "EDR"})
        self.assertIn("product_id", merge_label(merge_label({}, raw, image), pvl, image)["label_conflicts"])
        user = {"product_id": "M013142802SC"}
        from_user = merge_label(dict(user, raw_metadata=user), xml, image)
        self.assertEqual(merge_label(from_user, pvl, image)["label_conflicts"], ["product_id"])
        wrong_size = dict(pvl, fields=pvl["fields"] | {"lines": 9})
        self.assertEqual(merge_label(metadata, wrong_size, image)["label_conflicts"], ["lines"])

    def test_changed_or_missing_xml_invalidates_index_and_clears_old_fields(self):
        self.load(self.image)
        record = self.catalog.list(self.task)[0]
        replacement = observation(self.image, None).replace("Raw", "Calibrated")
        self.xml.write_text(replacement)
        self.assertEqual(inspect_reference(record,True)["status"], "metadata_changed")
        self.assertEqual(self.load(self.image)["updated"], 1)
        updated = self.catalog.list(self.task)[0]
        self.assertEqual(record["id"], updated["id"])
        self.assertNotIn("footprint", updated["metadata"])
        self.assertEqual(updated["metadata"]["level"], "CDR")
        self.xml.unlink()
        self.assertEqual(inspect_reference(updated,True)["status"], "metadata_changed")
        self.assertEqual(self.load(self.image)["updated"], 1)
        self.assertNotIn("label_metadata", self.catalog.list(self.task)[0]["metadata"])

    def test_same_stem_lro_label_and_filename_appended_candidates(self):
        self.xml.rename(Path(str(self.image)+".XML"))
        label = Path(str(self.image)+".XML")
        text = self.text.replace("http://www.kari.re.kr/kpds/mission/kplo/v1",
                                 "http://pds.nasa.gov/pds4/mission/lro/v1")
        label.write_text(text.replace("<m:orbit_number>", "<m:frame_id>RIGHT</m:frame_id><m:orbit_number>"))
        self.assertEqual(self.load(self.image)["pds4"], 1)
        self.assertEqual(self.catalog.list(self.task)[0]["metadata"]["frame_id"], "RIGHT")

    def test_missing_or_conflicting_geometry_does_not_invent_footprints(self):
        for text in (observation(self.image, None), self.text.replace("Moon","Mars"),
                     self.text.replace("Planetocentric","Planetographic"),
                     observation(self.image, [(1,1),(2,2)]),
                     observation(self.image, [(1,1),(2,2),(1,2),(2,1)])):
            self.xml.write_text(text)
            self.assertNotIn("footprint", read_label(self.image)["fields"])
        text = self.text.replace('unit="rad"', 'unit="unknown"').replace(
            "</g:Geometry>", '<g:phase_angle unit="deg">30</g:phase_angle></g:Geometry>')
        self.xml.write_text(text)
        result = read_label(self.image)
        for key in ("phase_deg","emission_deg"):
            self.assertNotIn(key, result["fields"])
            self.assertTrue(any(key in w for w in result["warnings"]))

    def test_reject_unsafe_duplicate_and_mismatched_records(self):
        name = self.image.name
        for text in (self.text.replace(name, "../"+name), self.text.replace(name,"other.cub"),
                     self.text.replace(name, str(self.image)), self.text.replace("6</file_size>","7</file_size>"),
                     self.text.replace("a"*32,"invalid"), self.text.replace(CORE, "urn:not:pds4"),
                     observation(self.image, more=area(name,6)), "<!DOCTYPE test>"+self.text, "<broken>",
                     self.text.replace("<title>", "<x>"*50+"<title>").replace("</title>", "</title>"+"</x>"*50)):
            self.xml.write_text(text)
            with self.subTest(text=text[:80]), self.assertRaises(ValidationError):
                read_label(self.image)
            self.assertTrue(self.catalog.import_path(self.task, str(self.image))["errors"])
        self.assertEqual(self.catalog.list(self.task), [])
        for raw in (b"<xml>\xff", b" "*(MAX_LABEL+1)):
            self.xml.write_bytes(raw)
            with self.assertRaises(ValidationError):
                Observation(self.xml)
        self.xml.write_text(self.text)
        self.image.with_suffix(".XML").write_text(self.text)
        with self.assertRaises(ValidationError):
            read_label(self.image)

    def test_no_symlinks_and_no_unsupported_indirect_paths(self):
        alternate = self.xml.rename(self.home / "external.xml")
        self.xml.symlink_to(alternate)
        with self.assertRaises(ValidationError):
            read_label(self.image)
        with self.assertRaises(ValidationError):
            self.catalog.import_path(self.task,str(self.xml))
        self.xml.unlink()
        self.xml.write_text(self.text)
        self.image.rename(self.home / "external.cub")
        self.image.symlink_to(self.home / "external.cub")
        self.assertTrue(self.catalog.import_path(self.task,str(self.xml))["errors"])
        self.assertEqual(self.catalog.list(self.task), [])


if __name__ == "__main__":
    unittest.main()
