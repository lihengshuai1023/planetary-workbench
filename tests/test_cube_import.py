"""只使用合成的 ISIS 标签和本地检索夹具。不解码影像，不推算足迹。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import stereo_pairs
from planetary_workbench.archive_files import attrs
from planetary_workbench.filechecks import inspect_reference
from planetary_workbench.labels import LIMIT, read_pvl_label
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION
from test_shapefiles import AVAILABLE
from test_stereo_pairs import rows, search


def cube(product="M101500739RE", time="2020-01-01T00:00:00Z", alpha=True):
    window = """  Group = AlphaCube
    AlphaSamples = 5064
    AlphaLines = 52224
    AlphaStartingSample = 2106.5
    AlphaStartingLine = 987.5
    AlphaEndingSample = 3437.5
    AlphaEndingLine = 2386.5
    BetaSamples = 1331
    BetaLines = 1399
  End_Group
""" if alpha else ""
    return f"""Object = IsisCube
  Object = Core
    StartByte = 4097
    Group = Dimensions
      Samples = 1331
      Lines = 1399
      Bands = 1
    End_Group
    Group = Pixels
      Type = Real
    End_Group
  End_Object
  Group = Instrument
    SpacecraftName = "LUNAR RECONNAISSANCE ORBITER"
    InstrumentId = NAC{product[-2]}
    TargetName = MOON
    StartTime = {time}
  End_Group
  Group = Archive
    OriginalProductId = nac00000001
    ProductId = {product}
  End_Group
{window}End_Object
Object = History
  ProductId = OTHER
End_Object
End
""".encode("ascii").ljust(4096, b" ") + b"\xffbinary payload"


class CubeImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "输入"
        self.root.mkdir()
        self.service = WorkbenchService(Path(temp.name) / "库")
        self.addCleanup(self.service.downloads.close)
        self.catalog = self.service.catalog
        self.task = self.service.store.create_task({"name": "裁片"})["id"]

    def put(self, name, data=None):
        file = self.root / name
        file.write_bytes(cube() if data is None else data)
        return file

    def ingest(self, path, **kw):
        result = self.catalog.import_path(self.task, str(path), **kw)
        self.assertEqual(result["errors"], [])
        return result

    def test_implicit_single_cube_and_explicit_read_share_unverified_metadata(self):
        file = self.put("M101500739RE_crop.CuB")
        self.ingest(file)
        entry, = self.catalog.list(self.task)
        data = entry["metadata"]
        self.assertFalse(entry["selected"])
        self.assertEqual(inspect_reference(entry, True)["status"], "attributes_match")
        self.assertEqual((data["product_id"], data["instrument"], data["observed_at"]),
                         ("M101500739RE", "NACR", "2020-01-01T00:00:00Z"))
        self.assertEqual((data["samples"], data["lines"]), (1331, 1399))
        self.assertEqual(data["metadata_status"], "label_fields_unverified")
        self.assertEqual(data["checksum_status"], "not_computed")
        self.assertEqual(data["footprint_status"], "not_available")
        self.assertNotIn("footprint", data)
        label = data["label_metadata"]
        self.assertEqual(label["status"], "parsed_unverified")
        self.assertTrue(label["alpha_window"])
        self.assertIn("AlphaCube", label["notice"])
        self.assertNotIn("raw_label", label)
        detail = self.catalog.detail(self.task, entry["id"])["metadata"]
        self.assertTrue(detail["label_metadata"]["raw_label"].endswith("\nEnd\n"))
        self.assertEqual(self.catalog.read_label(self.task, entry["id"])["metadata"], detail)
        with patch("planetary_workbench.catalog.read_pvl_label", side_effect=AssertionError("未变化不应重读")):
            self.assertEqual(self.ingest(file)["unchanged"], 1)
        file.with_suffix(".lbl").write_bytes(b"new companion")
        self.assertEqual(inspect_reference(entry, True)["status"], "metadata_changed")

    def test_directory_references_and_pipeline_do_not_open_cubes(self):
        path = self.put("1.cub")
        manual = self.put("2.cub")
        with patch.object(Path, "open", side_effect=AssertionError("批量登记不可打开影像")):
            self.assertEqual(self.ingest(self.root)["added"], 2)
        self.catalog.select_all(self.task, True)
        entries = {r["path"]: r["id"] for r in self.catalog.list(self.task)}
        other = [self.put("3.cub"), self.put("4.cub")]
        pipeline = self.put("5.cub")
        with patch.object(Path, "open", side_effect=AssertionError("仅记录路径和属性")):
            self.catalog.import_references(self.task, {p: attrs(p.stat()) for p in other})
            self.ingest(pipeline, imported_ids=[])
        self.assertTrue(all(r["metadata"]["metadata_status"] == "filename_only_unverified"
                            for r in self.catalog.list(self.task)))
        result = self.ingest(path)
        self.assertEqual((result["updated"], result["linked"]), (1, 0))
        single = self.catalog.detail(self.task, entries[str(path)])
        explicit = self.catalog.read_label(self.task, entries[str(manual)])
        for record in [single, explicit]:
            self.assertTrue(record["selected"])
            self.assertEqual(record["metadata"]["product_id"], "M101500739RE")
            self.assertTrue(record["metadata"]["label_metadata"]["alpha_window"])

    def test_independent_label_and_user_data_keep_priority(self):
        user = self.put("手录.cub")
        Path(str(user) + ".meta.json").write_text('{"product_id":"USER"}')
        detached = self.put("独立.cub")
        detached.with_suffix(".LBL").write_text("not a usable label")
        original = Path.open

        def guard(path, *args, **kwargs):
            if path.suffix.lower() in (".cub", ".lbl"):
                raise AssertionError("独立标签留待手动读取")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", guard):
            self.ingest(user)
            self.ingest(detached)
        entries = {r["path"]: r for r in self.catalog.list(self.task)}
        self.assertNotIn("label_metadata", entries[str(detached)]["metadata"])
        self.assertEqual(entries[str(user)]["metadata"]["product_id"], "USER")
        data = self.catalog.read_label(self.task, entries[str(user)]["id"])["metadata"]
        self.assertEqual(data["product_id"], "USER")
        self.assertIn("product_id", data["label_conflicts"])

    def test_unreadable_or_indirect_label_falls_back_to_filename_only(self):
        cases = [
            cube().split(b"\nEnd\n")[0],
            b"#\n" * (LIMIT // 2) + cube(),
            cube().replace(b"StartByte = 4097", b'^Core = "elsewhere.cub"'),
            b"PDS_VERSION_ID = PDS3\nPRODUCT_ID = M101500739RE\nEND\n",
            b"\0\xff"
        ]
        for i, content in enumerate(cases):
            self.ingest(self.put(f"unreadable{i}.cub", content))
        for entry in self.catalog.list(self.task):
            self.assertEqual(entry["metadata"]["metadata_status"], "filename_only_unverified")
            self.assertNotIn("label_metadata", entry["metadata"])

    def test_changes_during_probe_do_not_publish_a_stale_label(self):
        file = self.put("race.cub")
        self.ingest(self.root)
        before = self.catalog.list(self.task)

        def changed(path, **kwargs):
            result = read_pvl_label(path, **kwargs)
            file.write_bytes(b"replaced")
            return result

        with patch("planetary_workbench.catalog.read_pvl_label", changed):
            result = self.catalog.import_path(self.task, str(file))
        self.assertEqual(result["error_count"], 1)
        self.assertEqual(self.catalog.list(self.task), before)

    def test_identity_window_needs_all_eight_values(self):
        identity = (cube().replace(b"5064", b"1331").replace(b"52224", b"1399")
                    .replace(b"2106.5", b".5").replace(b"987.5", b"0.5")
                    .replace(b"3437.5", b"1331.5").replace(b"2386.5", b"1399.5"))
        for i, data in enumerate([identity, identity.replace(b"BetaLines = 1399", b""),
                                  identity.replace(b"0.5", b"0.50000000000000001")]):
            label = read_pvl_label(self.put(f"window{i}.cub", data))
            self.assertEqual(bool(label.get("alpha_window")), i != 0)

    @unittest.skipUnless(AVAILABLE, "需要投影和几何依赖")
    def test_crops_have_no_full_scene_outline_even_with_matching_id_and_time(self):
        self.service.store.update_task(self.task, {"revision": 1, "task": {"name": "裁片"}, "region": REGION})
        first, second = rows()[::2]
        # 一景沿用标准文件名，一景保留裁片后缀。目录导入后分别用重导和手动读标签补充声明。
        a = self.put(first["identifier"] + ".cub")
        b = self.put(second["identifier"] + "_crop.cub", cube(second["identifier"], second["start_time"]))
        self.ingest(self.root)
        self.ingest(a)
        self.catalog.read_label(self.task, next(r["id"] for r in self.catalog.list(self.task) if r["path"] == str(b)))
        self.catalog.select_all(self.task, True)
        sid = search(self.service, self.task)["id"]
        for query in [None, sid]:
            result = self.service.pairs.run(self.task, dict(source="local", selected=True, search_id=query))
            self.assertEqual(result["skipped"], {"缺少足迹": 2})
            self.assertEqual((result["supplemented"], result["matched"]), (0, 0))
            self.assertEqual(self.catalog.footprints(self.task, query), [])
        # 同一任务再加入两景整幅文件。补充只应落在对应的整幅记录，不能因景号相同污染裁片。
        full = self.root / "整幅"
        full.mkdir()
        for raw in (first, second):
            self.ingest(self.put(full / (raw["identifier"] + ".cub"), cube(raw["identifier"], raw["start_time"], False)))
        self.catalog.select_all(self.task, True)
        candidates = list(stereo_pairs.records(self.service, self.task, "local", sid, True))
        full_ids = {r["id"] for r in self.catalog.list(self.task) if Path(r["path"]).parent == full}
        self.assertEqual({r["id"] for r in candidates if r["supplemented"]}, full_ids)
        self.assertEqual({r["id"] for r in candidates if r["footprint"]}, full_ids)
        self.assertEqual(len(self.catalog.footprints(self.task, sid)), 2)
        result = self.service.pairs.run(self.task, dict(source="local", selected=True, search_id=sid))
        self.assertEqual(result["matched"], 1)
