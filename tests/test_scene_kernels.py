"""按景准备及相机初始化之间的数据约定。默认仅用临时目录，不访问外网。"""

import hashlib
import http.client
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import kplo_kernels as kplo
from planetary_workbench import lro_kernels as lro
from planetary_workbench import scene_kernels as sk
from planetary_workbench.domain import ValidationError

PREFIX = os.environ.get("PLANETARY_TEST_ISIS_PREFIX")
DATA = os.environ.get("PLANETARY_TEST_ISISDATA")
SHADOW = dict(sensor="shadowcam", product_id="M123456789SE", attached_camera=False,
              start="2023-01-06T13:10:11Z", stop="2023-01-06T13:10:15Z")
NAC = dict(sensor="nac", product_id="M117027072RE", attached_camera=False,
           start="2010-01-01T23:16:45.646", stop="2010-01-01T23:17:19.472")
FILES = {
    "kplo_sc": "kplo_sc_20230106_20230107_v01.bc", "kplo_d": "kplo_d_20230106_20230109_v00.bsp",
    "lrolc": "lrolc_2009365_2010032_v03.bc", "lrosc": "lrosc_2010001_2010011_v01.bc",
    "lrorg": "lrorg_2010001_2010091_v01.bsp",
}


def coverage(prefix, support, requests):
    return [[True] * len(ranges) for ranges in requests.values()]


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class Response(io.BytesIO):
    status = 200

    def __init__(self, data, etag=None):
        super().__init__(data)
        self.headers = {"ETag": '"' + (etag or md5(data)) + '"'}


class SceneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "view"
        self.data.mkdir()

    def write(self, name):
        path = self.data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(1024))
        return path

    def support(self):
        for name in ("base/kernels/lsk/naif0012.tls", "kplo/kernels/sclk/kplo_sclkscet_v939.tsc",
                     "lro/kernels/sclk/lro_clkcor_2026307_v00.tsc", "lro/kernels/tspk/de421.bsp",
                     "lro/kernels/tspk/moon_pa_de421_1900-2050.bpc"):
            self.write(name)

    def kernels(self):
        for key, name in FILES.items():
            self.write(sk._relative(key, name))

    def plan(self, *images, online=False):
        return sk.plan(self.root, self.root, [self.data], images, online=online)

    def local_archive(self):
        self.support()
        folder = lro.folder_for(self.root)
        files = {}
        for kind in lro.KINDS:
            contents = kind.encode().ljust(1024, b".")
            files[kind] = folder / (md5(contents) + "-" + FILES[kind])
            files[kind].write_bytes(contents)
        return files

    def use_cached(self, *images):
        with patch.object(lro, "_open", side_effect=AssertionError("不能联网")):
            sk.attach_cached_nac(self.root, self.root, self.data, images)

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_ready_cache_without_network_or_writes(self, check):
        from planetary_workbench.result_report import image_evidence

        files = self.local_archive()
        inputs = [dict(NAC), dict(NAC, product_id="M117027072LE")]
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        self.use_cached(*inputs)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.root.rglob("*")}, before)
        self.assertEqual(check.call_count, 1)
        self.assertEqual({-85600, -85610, -85000, -85}, {body for _, body in check.call_args.args[2]})
        for image in inputs:
            records = image["scene_kernels"]
            self.assertEqual(set(records), set(lro.KINDS) | {"lsk", "sclk", "orientation", "planetary"})
            for kind, path in files.items():
                self.assertEqual(records[kind]["source"], "cache")
                self.assertEqual(records[kind]["path"], str(path))
                self.assertEqual(records[kind]["md5"], md5(path.read_bytes()))
            self.assertFalse("lro_archive" in image)
            evidence = image_evidence(image, {})
            self.assertEqual({f["file"] for f in evidence["kernels"] if f.get("md5")},
                             {FILES[k] for k in files})
            self.assertNotIn(str(self.root), str(evidence))
        with tempfile.TemporaryDirectory(dir=self.root) as wd:
            ctx = SimpleNamespace(image=inputs[0], work=Path(wd), child_env={}, env={"isisdata": str(self.data)})
            self.assertIn("spk=" + str(files["lrorg"]), sk.prepare(ctx))
        files["lrorg"].write_bytes(b"X" * 1024)
        with self.assertRaisesRegex(ValidationError, "冻结输入"):
            sk.prepare(ctx)

    def test_cache_requires_complete_verified_camera_specific_intervals(self):
        self.local_archive()
        inputs = [dict(NAC), dict(NAC, product_id="M117027072LE")]
        def misses_right(prefix, support, requests):
            return [[body != -85610] * len(intervals) for (_, body), intervals in requests.items()]
        with patch.object(sk, "_coverage", side_effect=misses_right):
            self.use_cached(*inputs)
        self.assertNotIn("scene_kernels", inputs[0])
        self.assertIn("scene_kernels", inputs[1])

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_cache_invalid_partial_or_linked_is_not_applied(self, check):
        files = self.local_archive()
        path = files["lrosc"]
        alt = self.root / "other.bc"
        path.rename(alt)
        for stage in ("missing", "symlink", "corrupt", "valid"):
            with self.subTest(stage=stage):
                if stage == "symlink":
                    path.symlink_to(alt)
                if stage == "corrupt":
                    path.unlink()
                    path.write_bytes(bytes(1024))
                if stage == "valid":
                    path.write_bytes(alt.read_bytes())
                image = dict(NAC)
                self.use_cached(image)
                self.assertEqual("scene_kernels" in image, stage == "valid")
        (self.data / "base/kernels/lsk/naif0012.tls").unlink()
        image = dict(NAC)
        self.use_cached(image)
        self.assertNotIn("scene_kernels", image)

    def test_offline_cache_does_not_override_other_camera_sources(self):
        self.local_archive()
        with patch.object(sk, "plan", side_effect=AssertionError("不能覆盖现有来源")):
            self.use_cached(dict(NAC, scene_kernels={"from": "registered"}), dict(NAC, attached_camera=True),
                            dict(NAC, lro_archive={"prior": True}), dict(SHADOW))
            self.kernels()
            image = dict(NAC)
            self.use_cached(image)
        self.assertNotIn("scene_kernels", image)

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_empty_local_folders_do_not_mask_cache_or_missing_nac_kernels(self, check):
        from planetary_workbench.production_plan import _environment

        paths = self.local_archive()
        for kind in ("ck", "spk"):
            (self.data / "lro/kernels" / kind).mkdir()
        report = {"selected_prefix": str(self.root), "auxiliary": [{"name": "ISISDATA", "path": str(self.data)}]}
        for complete in (True, False):
            if not complete:
                paths["lrosc"].unlink()
            image = dict(NAC, name="input", level="calibrated")
            self.use_cached(image)
            blockers = []
            _environment(report, [], [image], "camera", [], blockers)
            self.assertEqual("scene_kernels" in image, complete)
            self.assertEqual(bool(blockers), not complete)

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_same_name_archive_uses_persisted_index_or_unambiguous_verified_copy(self, check):
        path = self.local_archive()["lrosc"]
        payload = b"B" * 1024
        other = path.parent / (md5(payload) + "-" + FILES["lrosc"])
        other.write_bytes(payload)
        first, second = path.parent.glob("*-" + FILES["lrosc"])
        image = dict(NAC)
        self.use_cached(image)
        self.assertNotIn("scene_kernels", image)
        self.assertIn("同名", " ".join(self.plan(NAC)["warnings"]))
        index = path.parent / "index.json"
        row = dict(name=FILES["lrosc"], start="2009-12-31", stop="2010-02-01", md5=md5(second.read_bytes()))
        index.write_text(json.dumps({"entries": [row]}))
        os.utime(index, (1000, 1000))
        self.use_cached(image)
        self.assertEqual(image["scene_kernels"]["lrosc"]["path"], str(second))
        self.assertEqual(index.stat().st_mtime, 1000)
        second.write_bytes(b"bad!" * 256)
        image = dict(NAC)
        self.use_cached(image)
        self.assertNotIn("scene_kernels", image)
        index.unlink()
        self.use_cached(image)
        self.assertEqual(image["scene_kernels"]["lrosc"]["path"], str(first))

    def test_cache_and_local_namesakes_have_separate_coverage_results(self):
        cached = self.local_archive()["lrosc"]
        local = self.write(sk._relative("lrosc", FILES["lrosc"]))
        for skip in (local, cached, None):
            def covers(prefix, support, requests):
                return [[Path(path) != skip] * len(intervals) for (path, _), intervals in requests.items()]
            image = dict(NAC)
            with patch.object(sk, "_coverage", side_effect=covers):
                self.use_cached(image)
            self.assertEqual(image["scene_kernels"]["lrosc"]["path"], str(cached if skip == local else local))

    def test_common_namesake_must_cover_each_camera_in_either_order(self):
        cached = self.local_archive()["lrolc"]
        local = self.write(sk._relative("lrolc", FILES["lrolc"]))
        def covers(prefix, support, requests):
            return [[not (Path(path) == local and body == -85610)] * len(intervals)
                    for (path, body), intervals in requests.items()]
        for swap in (True, False):
            inputs = [dict(NAC), dict(NAC, product_id="M117027072LE")]
            if swap:
                inputs.reverse()
            with patch.object(sk, "_coverage", side_effect=covers):
                self.use_cached(*inputs)
            for image in inputs:
                self.assertEqual(image["scene_kernels"]["lrolc"]["path"], str(cached))

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_preflight_explains_cache_failure_without_permitting_download(self, check):
        from planetary_workbench import production_plan as pp

        path = self.local_archive()["lrosc"]
        for name in ("campt", "python", "spiceinit"):
            self.write("bin/" + name).chmod(0o700)
        store = SimpleNamespace(data_dir=self.root, get_task=lambda _: {"name": "T", "revision": 1})
        cat = SimpleNamespace(store=store)
        report = {"selected_prefix": str(self.data), "auxiliary": [{"name": "ISISDATA", "path": str(self.data)}]}
        def preflight():
            image = dict(NAC, name="input", level="calibrated", size=1024)
            with patch.object(pp, "_images", return_value=[image]), patch.object(lro, "_open", side_effect=AssertionError):
                return pp.make_plan(cat, report, "T", {"mode": "camera", "image_ids": ["NAC"]})
        ready = preflight()
        self.assertTrue(ready["runnable"], ready["blockers"])
        self.assertEqual(preflight()["hash"], ready["hash"])
        self.assertEqual(ready["snapshot"]["budget"]["lro_bytes"], 0)
        path.write_bytes(bytes(1024))
        blocked = preflight()
        self.assertFalse(blocked["runnable"])
        self.assertIn("核缓存校验失败", "".join(blocked["snapshot"]["warnings"]))
        self.assertNotIn("lro_archive", blocked["snapshot"]["images"][0])

    def test_clock_checked_once_and_kernel_change_during_check_rejected(self):
        paths = self.local_archive()
        clocks = sk._time_sources
        def upgraded(roots, mission):
            result = clocks(roots, mission)
            self.write("lro/kernels/sclk/lro_clkcor_2026310_v00.tsc")
            return result
        image = dict(NAC)
        with patch.object(sk, "_time_sources", side_effect=upgraded), patch.object(
                sk, "_coverage", side_effect=coverage) as checked:
            self.use_cached(image)
        self.assertEqual(checked.call_args.args[1]["sclk"], image["scene_kernels"]["sclk"])
        def changed(*args):
            paths["lrorg"].write_bytes(b"X" * 1024)
            return coverage(*args)
        image = dict(NAC)
        with patch.object(sk, "_coverage", side_effect=changed), self.assertRaisesRegex(ValidationError, "发生变化"):
            self.use_cached(image)
        self.assertNotIn("scene_kernels", image)

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_repeated_offline_checks_rehash_only_changed_candidates(self, check):
        paths = self.local_archive()
        path = paths["lrosc"]
        for name in ("lrosc_0001001_0001002_v01.bc", "lrosc_9999364_9999365_v01.bc"):
            path.with_name(md5(bytes(1024)) + "-" + name).write_bytes(bytes(1024))
        with patch.object(lro, "_matches", wraps=lro._matches) as digest:
            for _ in range(2):
                image = dict(NAC)
                self.use_cached(image)
                self.assertIn("scene_kernels", image)
            self.assertEqual(check.call_count, 2)
            self.assertEqual(digest.call_count, 3)
            before = path.stat()
            other = path.with_suffix(".new")
            other.write_bytes(b"X" * before.st_size)
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
            other.replace(path)
            image = dict(NAC)
            self.use_cached(image)
            self.assertNotIn("scene_kernels", image)
            self.assertEqual(digest.call_count, 4)

    def test_offline_missing_and_pending_are_not_verified(self):
        with patch.object(lro, "_open", side_effect=AssertionError("不应联网")):
            result = self.plan(NAC, {**SHADOW, "attached_camera": True})
            self.assertEqual(len(result["scenes"]), 1)
            self.assertEqual(result["scenes"][0]["status"], "missing")
            self.assertTrue(result["blockers"])
            self.kernels()
            result = self.plan(NAC, SHADOW)
            self.assertFalse(result["blockers"])
            self.assertEqual([row["status"] for row in result["scenes"]], ["pending", "pending"])
            with self.assertRaisesRegex(ValidationError, "时钟核"):
                sk.verify(self.root, self.data, result)
            self.assertFalse((self.data / sk.MAP).exists())

    def test_duplicate_files_and_left_right_camera_coverage(self):
        self.support()
        self.kernels()
        left = {**NAC, "product_id": "M117027072LE"}
        with patch.object(sk, "_coverage", side_effect=coverage) as check:
            result = self.plan(NAC, NAC, left)
        self.assertEqual(len(result["files"]), 3)
        self.assertEqual(len(result["scenes"]), 2)
        self.assertEqual({body for _, body in check.call_args.args[2]}, {-85, -85000, -85600, -85610})
        for item in result["files"]:
            self.assertEqual(item["products"], [NAC["product_id"], left["product_id"]])
        for scene in result["scenes"]:
            self.assertEqual(scene["status"], "verified")

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_non_ascii_kernel_root_preserves_provenance_and_uses_isis_names(self, check):
        self.data = self.root / "资料 A+B, ($2)"
        self.support()
        self.kernels()
        with patch.object(lro, "_open", side_effect=AssertionError("不应联网")):
            sk.verify(self.root, self.data, self.plan(NAC, SHADOW))
            images = [dict(NAC), dict(SHADOW)]
            sk.attach(self.root, self.data, images)
            for image in images:
                with tempfile.TemporaryDirectory(dir=self.root) as wd:
                    ctx = SimpleNamespace(image=image, env={"isisdata": str(self.data)},
                                          work=Path(wd), child_env={})
                    args = sk.prepare(ctx)
                    self.assertTrue(all(s.isascii() and "$" not in s and "+" not in s for s in args))
                    for record in image["scene_kernels"].values():
                        path = Path(record["path"])
                        self.assertTrue(path.is_relative_to(self.data))
                        alias = Path(wd) / "scene-spice" / path.name
                        self.assertTrue(alias.is_symlink() and alias.samefile(path))
                        self.assertIn(str(alias.relative_to(wd)), " ".join(args))
                self.assertTrue(all(Path(record["path"]).stat().st_size == 1024
                                    for record in image["scene_kernels"].values()))

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_verify_merge_and_actual_spiceinit_arguments(self, check):
        self.support()
        self.kernels()
        sk.verify(self.root, self.data, self.plan(NAC))
        self.write("lro/kernels/sclk/lro_clkcor_2026320_v00.tsc")
        dest = self.root / "next"
        dest.mkdir()
        for key in ("lro", "kplo", "base"):
            (dest / key).symlink_to(self.data / key)
        sk.verify(self.root, dest, self.plan(SHADOW), previous_root=self.data)
        self.assertEqual(len(sk._read(dest)), 2)
        self.assertEqual(len(sk._read(self.data)), 1)
        cdr = {**NAC, "product_id": "M117027072RC"}
        shadow = {**SHADOW, "start": "2023-01-06T13:10:11.234Z"}
        before = check.call_count
        sk.attach(self.root, dest, [cdr, shadow])
        self.assertEqual(check.call_count, before + 1)
        self.assertTrue(cdr["scene_kernels"]["sclk"]["path"].endswith("lro_clkcor_2026307_v00.tsc"))
        for image, kind in ((cdr, "lrorg"), (shadow, "kplo_d")):
            work = self.root / image["sensor"]
            work.mkdir()
            ctx = SimpleNamespace(image=image, env={"isisdata": str(dest)}, work=work, child_env={})
            args = sk.prepare(ctx)
            self.assertIn("spk=" + str(self.data / sk._relative(kind, FILES[kind])), args)
            self.assertIn("ls=" + str(self.data / "base/kernels/lsk/naif0012.tls"), args)
            self.assertEqual(ctx.child_env["ISISDATA"], str(work / "isisdata"))
        (self.data / sk._relative("lrorg", FILES["lrorg"])).write_bytes(b"changed")
        with self.assertRaisesRegex(ValidationError, "引用发生变化"):
            sk.attach(self.root, dest, [dict(NAC)])

    def test_coverage_gap_does_not_publish(self):
        self.support()
        self.kernels()
        with patch.object(sk, "_coverage", side_effect=coverage):
            result = self.plan(SHADOW)
        with patch.object(sk, "_coverage", return_value=[[False], [True]]):
            self.assertEqual(self.plan(SHADOW)["scenes"][0]["status"], "missing")
            with self.assertRaisesRegex(ValidationError, "未连续覆盖"):
                sk.verify(self.root, self.data, result)
        self.assertFalse((self.data / sk.MAP).exists())

    @patch.object(sk, "_coverage", side_effect=coverage)
    def test_shadow_search_id_and_processing_levels_reuse_one_record(self, check):
        self.support()
        self.kernels()
        search = {**SHADOW, "product_id": "M123456789S"}
        sk.verify(self.root, self.data, self.plan(search))
        original = (self.data / sk.MAP).read_bytes()
        for suffix in ("E", "C"):
            row = {**SHADOW, "product_id": search["product_id"] + suffix}
            sk.attach(self.root, self.data, [row])
            self.assertIn("kplo_sc", row["scene_kernels"])
            sk.verify(self.root, self.data, self.plan(row), previous_root=self.data)
            self.assertEqual(original, (self.data / sk.MAP).read_bytes())
        with patch.object(sk, "MAP_LIMIT", 16), self.assertRaisesRegex(ValidationError, "64 MiB"):
            sk.verify(self.root, self.data, self.plan(NAC))
        self.assertEqual(original, (self.data / sk.MAP).read_bytes())

    def test_local_different_version_with_actual_coverage_wins(self):
        self.support()
        self.kernels()
        name = "kplo_sc_20230101_20230201_v03.bc"
        self.write(sk._relative("kplo_sc", name))

        def gap(prefix, support, requests):
            return [[not path.endswith(FILES["kplo_sc"])] for path, _ in requests]

        with patch.object(sk, "_coverage", side_effect=gap):
            plan = self.plan(SHADOW)
        self.assertFalse(plan["blockers"])
        self.assertTrue(plan["scenes"][0]["files"]["kplo_sc"].endswith(name))

    def test_preview_only_probes_needed_naif_file_once(self):
        for key in ("lrosc", "lrorg"):
            self.write(sk._relative(key, FILES[key]))
        rows = [{"name": FILES["lrolc"], "start": "2009-12-31", "stop": "2010-02-01", "md5": "0" * 32}]
        with (patch.object(lro, "_index", return_value=rows) as index,
              patch.object(lro, "_probe", return_value=2048) as probe):
            result = self.plan(NAC, {**NAC, "product_id": "M117027072LE"}, online=True)
        self.assertEqual(index.call_count, 1)
        self.assertEqual(probe.call_count, 1)
        self.assertFalse(result["blockers"])
        self.assertEqual(sum(item["source"] == "naif" for item in result["files"]), 1)
        self.assertFalse(list((self.root / "lro-spice").glob("*.bc")))

    def test_blocked_directory_only_looked_up_once(self):
        with patch.object(lro, "_index", side_effect=OSError("offline")) as index:
            plan = self.plan(NAC, {**NAC, "product_id": "M117027072LE"}, online=True)
        self.assertEqual(index.call_count, 1)
        self.assertTrue(plan["blockers"])

    def test_naif_timeout_retried_and_preview_shared(self):
        row = {"name": FILES["lrorg"], "md5": "f" * 32}
        folder = lro.folder_for(self.root)
        with patch.object(lro, "_probe", side_effect=[TimeoutError(), 1024]) as probe:
            self.assertEqual(lro.archive_item(folder, row)["size"], 1024)
            self.assertEqual(lro.archive_item(folder, row)["size"], 1024)
            self.assertEqual(probe.call_count, 2)

    def test_usgs_page_and_authenticated_cache_reuse(self):
        blob = b"DAF/CK  " + bytes(1024)
        name = FILES["kplo_sc"]
        prefix = kplo.PREFIX + "ck/kplo_sc_"
        row = (f'<Contents><Key>{kplo.PREFIX}ck/{name}</Key><Size>{len(blob)}</Size>'
               f'<ETag>"{md5(blob)}"</ETag></Contents>')
        first = '<IsTruncated>true</IsTruncated><NextContinuationToken>abc+/</NextContinuationToken>'
        second = '<IsTruncated>false</IsTruncated>' + row
        replies = [Response((f'<ListBucketResult xmlns="{kplo.NS[1:-1]}"><Prefix>{prefix}</Prefix>'
                             f'{body}</ListBucketResult>').encode()) for body in (first, second)]
        self.write(sk._relative("kplo_d", FILES["kplo_d"]))
        with patch.object(lro, "_open", side_effect=[*replies, Response(blob)]) as request:
            plan = self.plan(SHADOW, online=True)
            self.assertFalse(plan["blockers"])
            self.assertEqual(request.call_count, 2)
            self.assertIn("continuation-token=abc%2B%2F", request.call_args[0][0])
            item = next(f for f in plan["files"] if not f["path"])
            item["url"] = "https://example.invalid/"
            path = sk.obtain(self.root, self.root, item)
            self.assertEqual(request.call_args[0][0], kplo.url(name))
            self.assertEqual(path.read_bytes(), blob)
            self.assertTrue(kplo.matches(path))
            self.assertFalse(self.plan(SHADOW)["blockers"])
            self.assertEqual(sk.obtain(self.root, self.root, item), path)
            self.assertEqual(request.call_count, 3)
        path.write_bytes(bytes(len(blob)))
        self.assertTrue(self.plan(SHADOW)["blockers"])
        with self.assertRaisesRegex(ValidationError, "不符合官方校验"):
            sk.obtain(self.root, self.root, item)

    def test_interrupted_listing_and_invalid_calendar_row_do_not_abort_plan(self):
        self.write(sk._relative("kplo_d", FILES["kplo_d"]))
        with patch.object(lro, "_open", side_effect=http.client.IncompleteRead(b"", 4)):
            plan = self.plan(SHADOW, online=True)
        self.assertTrue(any("USGS 核目录读取中断" in reason for reason in plan["blockers"]))
        self.assertEqual([item["kind"] for item in plan["files"]], ["kplo_d"])
        prefix = kplo.PREFIX + "ck/kplo_sc_"
        rows = "".join(f'<Contents><Key>{kplo.PREFIX}ck/{name}</Key><Size>2048</Size>'
                       f'<ETag>"{md5(name.encode())}"</ETag></Contents>'
                       for name in (FILES["kplo_sc"], "kplo_sc_20230231_20230301_v01.bc"))
        raw = (f'<ListBucketResult xmlns="{kplo.NS[1:-1]}"><Prefix>{prefix}</Prefix>'
               f'{rows}<IsTruncated>false</IsTruncated></ListBucketResult>').encode()
        with patch.object(lro, "_open", return_value=Response(raw)):
            plan = self.plan(SHADOW, online=True)
        self.assertFalse(plan["blockers"])
        self.assertIn(FILES["kplo_sc"], [item["name"] for item in plan["files"]])

    def test_rejected_overrun_preserves_only_the_previous_checkpoint(self):
        body = b"DAF/CK  " + bytes(300000)
        item = dict(name=FILES["kplo_sc"], size=len(body), etag=md5(body))
        folder = self.root/"kplo-spice"
        folder.mkdir()
        part = kplo.partial(folder, item)
        part.write_bytes(body[:500])
        def response(tail):
            answer = Response(body[500:]+tail, item["etag"])
            answer.status = 206
            answer.headers["Content-Range"] = f"bytes 500-{len(body)-1}/{len(body)}"
            return answer
        for code in (412, 416):
            failure = urllib.error.HTTPError(kplo.url(item["name"]), code, "stale", {}, None)
            with patch.object(lro, "_open", side_effect=failure), self.assertRaisesRegex(ValidationError, "未拼接"):
                kplo.obtain(self.root, item, lambda: None)
        with patch.object(lro, "_open", return_value=response(b"extra")), self.assertRaisesRegex(ValidationError, "超过"):
            kplo.obtain(self.root, item, lambda: None)
        self.assertFalse((folder/item["name"]).exists())
        self.assertEqual(part.read_bytes(), body[:500])
        with patch.object(lro, "_open", return_value=response(b"")) as request:
            result = kplo.obtain(self.root, item, lambda: None)
        self.assertEqual(request.call_args.args[1]["Range"], f"bytes=500-{len(body)-1}")
        self.assertEqual(result.read_bytes(), body)

    def test_local_write_failure_is_not_retried_as_network_outage(self):
        body = b"DAF/CK  " + bytes(1024)
        item = dict(name=FILES["kplo_sc"], size=len(body), etag=md5(body))
        with patch.object(lro, "_open", side_effect=lambda *_: Response(body)) as request:
            with io.BytesIO() as stream, patch.object(stream, "write", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(ValidationError, "写入.*磁盘"):
                    kplo._resume(stream, item, lambda: None, lambda *_: None)
        request.assert_called_once()

    def test_cached_kernel_must_match_type_as_well_as_etag(self):
        body = b"DAF/SPK " + bytes(1024)
        item = dict(name=FILES["kplo_sc"], size=len(body), etag=md5(body))
        target = self.root/"kplo-spice"/item["name"]
        target.parent.mkdir()
        target.write_bytes(body)
        target.with_suffix(".bc.etag.json").write_text(json.dumps(item))
        self.assertFalse(kplo.matches(target))
        with patch.object(lro, "_open", side_effect=AssertionError), self.assertRaisesRegex(ValidationError, "官方校验"):
            kplo.obtain(self.root, item, lambda: None)
        self.assertEqual(target.read_bytes(), body)

    def test_usgs_wrong_checksum_and_escape_fail_closed(self):
        name = FILES["kplo_sc"]
        data = b"DAF/CK  " + bytes(1024)
        item = dict(source="isis", name=name, relative_path=sk._relative("kplo_sc", name),
                    kind="kplo_sc", size=len(data), etag="0" * 32)
        with patch.object(lro, "_open", return_value=Response(data, item["etag"])):
            with self.assertRaisesRegex(ValidationError, "校验不通过"):
                sk.obtain(self.root, self.root, item)
            self.assertEqual(list((self.root / "kplo-spice").iterdir()), [])
        for key in ("../" + name, name + "?a=1", "kplo_sc_20230106_20230107_v00.bsp"):
            with self.assertRaises(ValidationError):
                kplo.url(key)

    def test_interrupted_download_resumes_only_same_version(self):
        from planetary_workbench.auxiliary import AuxiliaryStopped
        name=FILES["kplo_sc"]
        blob=b"DAF/CK  "+bytes(701230)
        item=dict(source="isis",name=name,relative_path=sk._relative("kplo_sc",name),
                  kind="kplo_sc",size=len(blob),etag=md5(blob))
        def interrupt(name,pos,size):
            if pos:
                raise AuxiliaryStopped()
        with patch.object(lro,"_open",return_value=Response(blob)),self.assertRaises(AuxiliaryStopped):
            sk.obtain(self.root,self.root,item,progress=interrupt)
        offset=sk.partial_bytes(self.root,item)
        self.assertGreater(offset,0)
        self.assertEqual(sk.partial_bytes(self.root,dict(item,etag="a"*32)),0)
        with patch.object(lro,"_open",return_value=Response(blob)),self.assertRaisesRegex(ValidationError,"续传范围"):
            sk.obtain(self.root,self.root,item)
        self.assertEqual(sk.partial_bytes(self.root,item),offset)
        response=Response(blob[offset:],item["etag"])
        response.status=206
        response.headers.update({"Content-Range":f"bytes {offset}-{len(blob)-1}/{len(blob)}"})
        with patch.object(lro,"_open",return_value=response) as remote:
            path=sk.obtain(self.root,self.root,item)
        self.assertEqual(remote.call_args.args[1]["Range"],f"bytes={offset}-{len(blob)-1}")
        self.assertEqual(path.read_bytes(),blob)
        self.assertTrue(kplo.matches(path))
        self.assertEqual(sk.partial_bytes(self.root,item),0)

    def test_multipart_etag(self):
        first = b"x" * 8 * 1024**2
        second = b"y" * 100
        etag = md5(bytes.fromhex(md5(first) + md5(second))) + "-2"
        self.assertTrue(kplo._digest(io.BytesIO(first + second), len(first + second), etag, lambda: None))
        self.assertFalse(kplo._digest(io.BytesIO(first + second[:-1]), len(first + second), etag, lambda: None))

    @unittest.skipUnless(PREFIX and DATA, "需要已安装的 CSPICE 和本地 ShadowCam 核")
    def test_cspice_interval_real_shadowcam(self):
        ck = Path(DATA) / sk._relative("kplo_sc", FILES["kplo_sc"])
        spk = Path(DATA) / sk._relative("kplo_d", FILES["kplo_d"])
        if not ck.is_file() or not spk.is_file():
            self.skipTest("缺少 2023-01-06 对应的 KPLO 文件")
        support = sk._time_sources([Path(DATA)], "kplo")
        windows = [("2023-01-06T13:10:11", "2023-01-06T13:10:15"),
                   ("2023-01-06T13:10:11", "2023-01-15T01:00:00")]
        outcomes = sk._coverage(PREFIX, support, {(str(ck), -155000): windows, (str(spk), -155): windows})
        self.assertEqual(outcomes, [[True, False], [True, False]])

    @unittest.skipUnless(PREFIX and DATA, "需要包含 spiceypy、CSPICE 的科研环境和 LRO 基础时钟核")
    def test_cspice_nac_interior_gap_in_one_camera_only(self):
        python = Path(PREFIX) / "bin/python"
        support = sk._time_sources([Path(DATA)], "lro")
        if len(support) != 2 or not python.is_file():
            self.skipTest("缺少 LRO 时钟、闰秒核或科研解释器")
        for folder in ("ck", "spk"):
            (self.data / "lro/kernels" / folder).mkdir(parents=True, exist_ok=True)
        for item in support.values():
            dest = self.data / item["relative_path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(item["path"])
        # 仅用临时目录合成两套相机 CK，左右片具有完全相同的起止时刻。
        script = """
import sys
try:
    import spiceypy as sp
    import numpy as np
except ImportError:
    sys.exit(77)
for path in sys.argv[1:]:
    sp.furnsh(path)
et = sp.str2et('2010-01-01T23:16:45.646')
ticks = np.array([sp.sce2c(-85, et + offset) for offset in (-1, 3, 6, 42)])
for name, bodies in [('lrolc_2009365_2010032_v03.bc', [-85600, -85610]), ('lrosc_2010001_2010011_v01.bc', [-85000])]:
    handle = sp.ckopn('lro/kernels/ck/' + name, 'SYNTHETIC', 0)
    for body in bodies:
        starts = ticks[::2].copy() if body == -85600 else ticks[:1]
        sp.ckw03(handle, ticks[0], ticks[-1], body, 'J2000', False, 'TEST', 4, ticks,
                 np.array([[1., 0., 0., 0.]] * 4), np.zeros((4, 3)), len(starts), starts)
    sp.ckcls(handle)
handle = sp.spkopn('lro/kernels/spk/lrorg_2010001_2010091_v01.bsp', 'SYNTHETIC', 0)
sp.spkw08(handle, -85, 301, 'J2000', et-1, et+59, 'TEST', 1, 3, np.ones((3, 6)), et-1, 30.)
sp.spkcls(handle)
"""
        proc = subprocess.run([str(python), "-I", "-B", "-c", script, *[v["path"] for v in support.values()]],
                              cwd=self.data, timeout=30)
        if proc.returncode == 77:
            self.skipTest("未安装可用于构造测试核的 spiceypy")
        proc.check_returncode()
        left = {**NAC, "product_id": "M117027072LE"}
        plan = sk.plan(self.root, PREFIX, [self.data], [NAC, left])
        self.assertEqual([s["status"] for s in plan["scenes"]], ["verified", "missing"])
        self.assertIn("lrolc", plan["scenes"][1]["detail"])


if __name__ == "__main__":
    unittest.main()
