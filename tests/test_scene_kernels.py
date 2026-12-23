"""按景准备及相机初始化之间的数据约定。默认仅用临时目录，不访问外网。"""

import hashlib
import io
import os
import subprocess
import tempfile
import unittest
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
