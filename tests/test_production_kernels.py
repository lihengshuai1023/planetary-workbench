"""用内存归档测试 LRO 时间选择、固定来源和校验，不接触本机核目录。"""

import hashlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import lro_kernels as lro
from planetary_workbench.domain import ValidationError

IMAGE = {"product_id": "M117027072RE", "start": "2010-01-01T23:16:45.646", "stop": "2010-01-01T23:17:19.472"}
CK = "lrosc_2010001_2010011_v01.bc"
LROC = "lrolc_2009365_2010032_v03.bc"
SPK = "lrorg_2010001_2010091_v01.bsp"


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def fixture():
    rows = []
    hashes = []
    for name, kind in [(CK, "ck"), (LROC, "ck"), (SPK, "spk")]:
        path = "data/" + kind + "/" + name
        label = path.rsplit(".", 1)[0] + ".lbl"
        rows.append(
            f'2009-12-31T00:00:00.021,2010-02-02T00:00:31.943,"{label}  ","LRO-L-SPICE-6-V1.0",2010-01-01T00:00:00,"0001",2010-01-01,"{kind.upper()}  ","{name}  ","lrosp_1000"\r\n'
        )
        hashes.append(f"{md5(name.encode())}  {path}   \r\n")
    index = "".join(rows).encode("ascii")
    return index, ("".join(hashes) + md5(index) + "  index/index.tab  \r\n").encode()


class Reply(io.BytesIO):
    def __init__(self, payload, content_range):
        super().__init__(payload)
        self.headers = {"Content-Range": content_range}
        self.status = 206


class KernelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.payload = b"DAF/CK  " + bytes(2040)
        self.item = {"name": CK, "md5": md5(self.payload), "size": len(self.payload)}

    def test_isis_kernel_alias_cannot_replace_an_existing_directory_or_unsafe_filename(self):
        original = self.root / "场景" / CK
        original.parent.mkdir()
        original.write_bytes(self.payload)
        with tempfile.TemporaryDirectory(dir=self.root) as wd:
            work = Path(wd)
            (work / "scene-spice").symlink_to(original.parent, target_is_directory=True)
            with self.assertRaises(ValidationError):
                lro.kernel_paths(work, {"ck": original})
            with self.assertRaises(ValidationError):
                lro.kernel_paths(work, {"ck": original.with_name("bad,other.bc")}, fallback=True)
            alias = lro.kernel_paths(work, {"ck": original}, fallback=True)["ck"]
            self.assertFalse(alias.is_absolute())
            self.assertTrue((work / alias).samefile(original))
        self.assertEqual(original.read_bytes(), self.payload)

    def test_index_is_checked_against_downloaded_pds_table(self):
        index, hashes = fixture()
        result = lro.parse_index(index, hashes)
        self.assertEqual(len(result), 3)
        self.assertEqual(lro.choose(result, IMAGE)["lrolc"]["name"], LROC)
        for invalid in (hashes + hashes, hashes.upper(), b""):
            with self.assertRaises(ValidationError):
                lro.parse_index(index, invalid)
        with self.assertRaises(ValidationError):
            lro.parse_index(index + b"x", hashes)

    def test_margin_and_complete_time_range_beat_filename_version(self):
        rows = lro.parse_index(*fixture())
        rows.append(
            {
                "name": "lrolc_2009334_2010001_v04.bc",
                "start": "2009-11-30T00:00:00",
                "stop": "2010-01-02T00:00:04.855",
                "md5": "0" * 32,
            }
        )
        self.assertEqual(lro.choose(rows, IMAGE)["lrolc"]["name"], LROC)
        with self.assertRaisesRegex(ValidationError, "覆盖整景"):
            lro.choose(rows, IMAGE | {"stop": "2010-02-03T10:10:10"})
        with self.assertRaisesRegex(ValidationError, "结束时间"):
            lro.choose(rows, IMAGE | {"stop": "2009-12-31T10:10:10"})

    def test_malformed_name_does_not_hide_valid_checksum_bound_rows(self):
        index, hashes = fixture()
        updated = index + index.splitlines()[0].replace(CK.encode(), b"lrosc_unsupported.bc")
        hashes = hashes.replace(md5(index).encode(), md5(updated).encode())
        self.assertEqual(lro.choose(lro.parse_index(updated, hashes), IMAGE)["lrosc"]["name"], CK)

    def test_recheck_rebuilds_damaged_metadata_only_after_success(self):
        saved = self.root / "index.json"
        for bad in ('{"entries":', '{"entries":[]}', '{"entries":[{"name":"missing"}]}'):
            saved.write_text(bad)
            with patch.object(lro, "_open", side_effect=http.client.IncompleteRead(b"", 1)):
                with self.assertRaisesRegex(ValidationError, "读取中断"):
                    lro._index(self.root)
            self.assertEqual(saved.read_text(), bad)
            with patch.object(lro, "_read_index", side_effect=fixture()) as read:
                result = lro._index(self.root)
                self.assertEqual(lro._index(self.root), result)
                self.assertEqual(read.call_count, 2)
                self.assertEqual(lro.choose(result, IMAGE)["lrosc"]["name"], CK)

        meta = lro._target(self.root, self.item).with_suffix(".size.json")
        for bad in ('{}', '{"size":true}', '{"size":12}', '{'):
            meta.write_text(bad)
            with patch.object(lro, "_probe", return_value=2048) as probe:
                for _ in range(2):
                    self.assertEqual(lro.archive_item(self.root, self.item)["size"], 2048)
                probe.assert_called_once()
            self.assertEqual(json.loads(meta.read_text()), {"size": 2048})

    def test_old_cache_without_size_record_requires_correct_digest(self):
        path = lro._target(self.root, self.item)
        path.write_bytes(bytes(len(self.payload)))
        with patch.object(lro, "_probe", side_effect=ValidationError("offline")), self.assertRaises(ValidationError):
            lro.archive_item(self.root, self.item)
        path.write_bytes(self.payload)
        with patch.object(lro, "_open", side_effect=AssertionError):
            self.assertEqual(lro.archive_item(self.root, self.item)["size"], len(self.payload))
        self.assertEqual(json.loads(path.with_suffix(".size.json").read_text()), {"size": 2048})

    def test_malformed_range_and_short_header_preserve_checkpoint(self):
        for body in (self.payload[:6], self.payload[:1025]):
            with patch.object(lro, "_open", return_value=Reply(body, "bytes 0-1023/2048")):
                with self.assertRaisesRegex(ValidationError, "范围或文件头"):
                    lro.archive_item(self.root, self.item)
        with patch.object(lro, "_open", side_effect=[http.client.IncompleteRead(b"", 1),
                                                     Reply(self.payload[:1024], "bytes 0-1023/2048")]):
            self.assertEqual(lro.archive_item(self.root, self.item)["size"], 2048)
        target = lro._target(self.root, self.item)
        part = target.with_suffix(".bc.part")
        part.write_bytes(self.payload[:100])
        reply = Reply(self.payload[100:]+b"extra", "bytes 100-2047/2048")
        with patch.object(lro, "_open", return_value=reply), self.assertRaisesRegex(ValidationError, "超过请求范围"):
            lro.obtain(self.root, self.item, lambda: None, lambda *_: None)
        self.assertFalse(target.exists())
        self.assertEqual(part.read_bytes(), self.payload[:100])

    def test_only_three_fixed_kernel_types_are_permitted(self):
        self.assertTrue(lro._url(CK).endswith("/data/ck/" + CK))
        for bad in (
            "../file",
            "https://example.org/" + CK,
            CK + "?q=1",
            "lrolc_2009365_2010032_v03.bsp",
            "x.bc",
        ):
            with self.assertRaises(ValidationError):
                lro._url(bad)

    def test_preview_records_sizes_and_caches_without_downloading_kernels(self):
        for name in (
            "sclk/lro_clkcor_2026307_v00.tsc",
            "tspk/de421.bsp",
            "tspk/moon_pa_de421_1900-2050.bpc",
        ):
            file = self.root / "lro/kernels" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"fixture")
        with (
            patch.object(lro, "_read_index", side_effect=fixture()),
            patch.object(lro, "_probe", return_value=8192) as probe,
        ):
            images = [dict(IMAGE), dict(IMAGE)]
            n = lro.plan_archive(self.root, images, self.root)
            self.assertEqual(n, 8192 * 3)
            self.assertEqual(probe.call_count, 3)
        with patch.object(lro, "_open", side_effect=AssertionError("不应重复查远端")):
            self.assertEqual(lro.plan_archive(self.root, images, self.root), n)
        self.assertFalse(list((self.root / "lro-spice").glob("*.bc")))

    def test_range_validation_retry_and_checksum_reuse(self):
        part = lro._target(self.root, self.item).with_suffix(".bc.part")
        part.write_bytes(self.payload[:512])
        reply = Reply(self.payload[512:], "bytes 512-2047/2048")
        with patch.object(lro, "_open", side_effect=[OSError("timeout"), reply]) as request:
            path = lro.obtain(self.root, self.item, lambda: None, lambda *_: None)
            self.assertEqual(path.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(request.call_args.args[1]["Range"], "bytes=512-2047")
            self.assertEqual(lro.obtain(self.root, self.item, lambda: None, lambda *_: None), path)
            self.assertEqual(request.call_count, 2)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValidationError, "损坏"):
            lro.obtain(self.root, self.item, lambda: None, lambda *_: None)

    def test_wrong_chunk_or_digest_never_published(self):
        for reply in (Reply(self.payload, "bytes 1-2048/2048"), Reply(bytes(2048), "bytes 0-2047/2048")):
            with patch.object(lro, "_open", return_value=reply), self.assertRaises(ValidationError):
                lro.obtain(self.root, self.item, lambda: None, lambda *_: None)
            self.assertFalse(lro._target(self.root, self.item).exists())

    def test_prefetch_writes_in_order_and_retains_only_contiguous_chunks(self):
        data = bytes(range(251))*11
        item = dict(self.item, size=len(data), md5=md5(data))
        block_size = 512
        part = lro._target(self.root, item).with_suffix(".bc.part")
        second_ready = threading.Event()
        requested = []

        def serve(url, headers):
            start, end = map(int, headers["Range"].split("=")[1].split("-"))
            requested.append(start)
            if start == 0:
                self.assertTrue(second_ready.wait(5))
            if start == block_size:
                second_ready.set()
            return Reply(data[start:end+1], f"bytes {start}-{end}/{len(data)}")

        def pause(name, offset, size):
            if offset == 2*block_size:
                raise InterruptedError("暂停")

        with patch.object(lro, "BLOCK", block_size), patch.object(lro, "_open", side_effect=serve):
            with self.assertRaises(InterruptedError):
                lro.obtain(self.root,item,lambda: None,pause)
            self.assertEqual(part.read_bytes(),data[:2*block_size])
            requested.clear()
            result = lro.obtain(self.root,item,lambda: None,lambda *_: None)
            self.assertEqual(result.read_bytes(),data)
            self.assertEqual(sorted(requested),list(range(2*block_size,len(data),block_size)))
            self.assertFalse(part.exists())

    def test_partial_file_link_not_followed(self):
        other = self.root / "unrelated"
        other.write_bytes(b"original")
        lro._target(self.root, self.item).with_suffix(".bc.part").symlink_to(other)
        with self.assertRaises(ValidationError):
            lro.obtain(self.root, self.item, lambda: None, lambda *_: None)
        self.assertEqual(other.read_bytes(), b"original")

    def test_temporary_db_only_references_pinned_clock(self):
        work = self.root / "work"
        work.mkdir()
        clock = "lro_clkcor_2026307_v00.tsc"
        for name in ("sclk", "tspk"):
            (self.root / "lro" / "kernels" / name).mkdir(parents=True, exist_ok=True)
        overlay = lro.overlay(work, self.root, clock)
        db = (overlay / "lro/kernels/sclk/kernels.0001.db").read_text()
        self.assertIn(clock, db)
        self.assertNotIn("?", db)
        self.assertFalse((self.root / "lro/kernels/sclk/kernels.0001.db").exists())
