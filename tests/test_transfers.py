"""归档下载测试仅用临时目录和假响应，真实小文件验收需显式启用。"""

import base64
import hashlib
import io
import json
import os
import ssl
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import archive_files, download_manifest, online_search, transfer_worker
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import LocalServer
from planetary_workbench.service import WorkbenchService

FIXTURES = Path(__file__).parent / "fixtures"
RAW_NAME = "M013049982SE.cub"
RAW = b"Object = IsisCube\n" + b"raw scientific fixture" * 1200
ETAG = '"test-version-one"'


def xml_for(content=RAW, filename=RAW_NAME):
    return (
        f'<Product_Observational xmlns="http://pds.nasa.gov/pds4/pds/v1"><File_Area_Observational>'
        f'<File><file_name>{filename}</file_name><file_size unit="byte">{len(content)}</file_size>'
        f"<md5_checksum>{hashlib.md5(content).hexdigest()}</md5_checksum></File>"
        "</File_Area_Observational></Product_Observational>"
    ).encode()


class Body(io.BytesIO):
    def __init__(self, url, payload=RAW, total=None, offset=0, etag=ETAG, headers=None):
        super().__init__(payload)
        self.url = url
        self.status = 206 if offset else 200
        total = total if total is not None else len(payload) + offset
        self.headers = {"Content-Length": str(total - offset)}
        if etag:
            self.headers["ETag"] = etag
        if offset:
            self.headers["Content-Range"] = f"bytes {offset}-{total - 1}/{total}"
        self.headers.update(headers or {})

    def geturl(self):
        return self.url


class TransferFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "月球数据 01"
        self.service = WorkbenchService(self.root / "state")
        self.tid = self.service.store.create_task({"name": "test"})["id"]
        with patch.object(
            online_search,
            "fetch",
            return_value=(json.loads((FIXTURES / "ser_shadowcam.json").read_text()), "fixture"),
        ):
            self.search = self.service.searches.search(self.tid, {"use_region": False, "text": "M013049982"})
        self.sid = self.search["id"]
        self.manager = self.service.transfers

    def plan(self, names=(RAW_NAME,), labels=False, real=False):
        planner = self.service.downloads
        product = self.search["items"][0]
        if real:
            catalog = planner.catalog(self.tid, self.sid, product["id"])
        else:
            links = "file_links_lroc.html" if product["instrument"] == "LROC NAC" else "file_links_shadowcam.html"
            page = Body(product["source_url"], (FIXTURES / links).read_bytes())
            with patch.object(download_manifest, "request", return_value=page):
                catalog = planner.catalog(self.tid, self.sid, product["id"])
        revision = planner.cart(self.tid, self.sid)["revision"]
        ids = [f["id"] for f in catalog["files"] if f["filename"] in names]
        self.assertEqual(len(ids), len(names))
        cart = planner.select(
            self.tid,
            self.sid,
            {
                "catalog_id": catalog["id"],
                "file_ids": ids,
                "include_labels": labels,
                "expected_revision": revision,
            },
        )
        if real:
            cart = planner.check(self.tid, self.sid)
            self.assertEqual(cart["unknown_size_count"], 0)
            self.assertLess(cart["known_bytes"], 4 * 1024**2)
        self.manifest = planner.create(
            self.tid, self.sid, {"target_directory": "", "expected_revision": cart["revision"]}
        )
        self.file = next(f for f in self.manifest["files"] if f["filename"] == names[0])
        self.payload = {
            "search_id": self.sid,
            "manifest_id": self.manifest["id"],
            "target_directory": str(self.target),
        }
        self.output = self.target / self.file["relative_path"]
        return self.payload

    def run_transfer(self, response, previous=None, action="resume", payload=None):
        def spawn(job_id, lock):
            return transfer_worker.execute(self.manager.store, job_id)

        with (
            patch.object(self.manager, "_spawn", side_effect=spawn),
            patch.object(download_manifest, "request", side_effect=response) as request,
        ):
            self.http = request
            if previous is not None:
                return self.manager.action(self.tid, previous["id"], action)
            return self.manager.start(self.tid, payload if payload is not None else self.payload)


class TransferTests(TransferFixture):
    def test_confirmed_board_handoff_is_pinned_to_completed_batch(self):
        from planetary_workbench.workflow_board import board
        from planetary_workbench.workflow_path import register
        self.plan(labels=True)
        job=self.run_transfer(lambda url,**kw:Body(url,xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(job["status"],"completed",job["error"])
        plan=dict(version=1,revision=1,search_id=self.sid,manifest_id=self.manifest["id"],stale=False,
                  options=dict(mode="single"),input_ids=[],items=[dict(scene="A",local={"available":False})],
                  pending=["A"])
        def saved(*args,refresh=False,manifest_id=None,**kw):
            if refresh:
                self.assertEqual(manifest_id,self.manifest["id"])
                refs=self.service.catalog.references(self.tid)
                self.assertEqual(len(refs),1)
                self.assertFalse(refs[0]["selected"])
                return dict(plan,input_ids=[refs[0]["id"]],pending=[])
            return plan
        with patch("planetary_workbench.selection_apply.saved",side_effect=saved), \
                patch.object(download_manifest,"request",side_effect=AssertionError("禁止联网")):
            current=board(self.service,self.tid,{})
            h=current["path"]["handoff"]
            self.assertFalse(h["pending"])
            self.assertEqual(h["id"],job["id"])
            self.assertIsNone(board(self.service,self.tid,dict(route="dem"))["path"]["handoff"])
            plan["version"]=2
            with self.assertRaises(ConflictError):
                register(self.service,self.tid,dict(key=h["key"]))
            self.assertFalse(self.service.catalog.references(self.tid))
            plan["version"]=1
            result=register(self.service,self.tid,dict(key=h["key"]))
            self.assertEqual((result["linked"],result["remaining"]),(1,0))

    def test_large_resume_headers_without_large_payload(self):
        # Only exercise the range protocol. No sparse file or 5 GiB allocation.
        offset=5*1024**3+17
        total=offset+6
        file=dict(url="https://archive.invalid/fixture",filename=RAW_NAME,size_bytes=total)
        state=dict(etag=ETAG,total_bytes=total,resolved_url=file["url"])
        worker=transfer_worker.Transfer(None,{},[])
        with patch.object(download_manifest,"request",return_value=Body(file["url"],b"sample",offset=offset)) as request:
            with worker.remote(file,state,offset) as response:
                self.assertEqual(request.call_args.kwargs["headers"]["Range"],f"bytes={offset}-")
                start,info=archive_files.response_info(response,file,offset,state)
                self.assertEqual((start,info["total_bytes"]),(offset,total))
                response.headers["Content-Range"]=f"bytes 17-{total-1}/{total}"
                with self.assertRaises(ValidationError):
                    archive_files.response_info(response,file,offset,state)

    def test_slow_chunks_and_disconnect_resume_exactly(self):
        self.plan()
        calls=[]
        class Slow(Body):
            def read1(self, n):
                if self.tell()>=173*3 and len(calls)==1:
                    raise ConnectionResetError("slow fixture")
                return self.read(min(173,n))
        def response(url, headers, **kwargs):
            calls.append(headers)
            offset=0 if len(calls)==1 else 519
            return Slow(url,RAW[offset:],offset=offset)
        with patch.object(transfer_worker.time,"sleep"):
            job=self.run_transfer(response)
        self.assertEqual(job["status"],"completed",job["error"])
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[1]["Range"],"bytes=519-")
        self.assertEqual(calls[1]["If-Range"],ETAG)
        self.assertEqual(self.output.read_bytes(),RAW)

    def test_short_read_and_wrapped_tls_eof_resume_validated_prefix(self):
        self.plan()
        attempts = []
        def reply(url, headers, **kwargs):
            attempts.append(headers)
            if len(attempts)==1:
                return Body(url, RAW[:312], len(RAW))
            self.assertEqual(headers["Range"], "bytes=312-")
            self.assertEqual(headers["If-Range"], ETAG)
            if len(attempts)==2:
                raise urllib.error.URLError(ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING"))
            return Body(url, RAW[312:], offset=312)

        with patch.object(transfer_worker.time,"sleep") as wait:
            done = self.run_transfer(reply)
        self.assertEqual(wait.call_count,15)
        self.assertEqual(done["status"],"completed",done["error"])
        self.assertEqual(done["files"][0]["connection_retries"],2)
        self.assertEqual(self.output.read_bytes(),RAW)

    def test_eof_retries_bounded_cancellable_and_no_retry_bad_certificate(self):
        self.plan()
        eof = ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")
        with patch.object(transfer_worker.time,"sleep"):
            failed = self.run_transfer(eof)
        self.assertEqual(self.http.call_count,3)
        self.assertIn("加密连接提前断开",failed["error"])
        cert = urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))
        self.assertFalse(download_manifest.transient_error(cert))
        self.assertIn("安全证书",transfer_worker.error_message(cert))
        self.assertIn("空间",transfer_worker.error_message(OSError(transfer_worker.errno.ENOSPC,"test")))
        self.assertEqual(self.run_transfer(cert,failed,"retry")["status"],"failed")
        self.assertEqual(self.http.call_count,1)
        def pause(_):
            if wait.call_count == 1:
                self.manager.action(self.tid,failed["id"],"pause")
        with patch.object(transfer_worker.time,"sleep",side_effect=pause) as wait:
            paused=self.run_transfer(lambda url,**kw:Body(url,RAW[:30],len(RAW)),failed,"retry")
        self.assertEqual(paused["status"],"paused",paused["error"])
        self.assertEqual(paused["downloaded_bytes"],30)
        self.assertEqual(self.http.call_count,1)

    def test_register_complete_image_before_failed_sibling_and_retry(self):
        other="M013049982SC.cub"
        self.plan((RAW_NAME,other),labels=True)
        def partial(url,**kw):
            if url.endswith(".xml"):
                return Body(url,xml_for(filename=url.rsplit("/",1)[1][:-4]+".cub"))
            return Body(url,RAW if url.endswith(RAW_NAME) else b"bad")
        job=self.run_transfer(partial)
        self.assertEqual(job["status"],"failed")
        result=self.manager.import_images(self.tid,job["id"],self.service.catalog)
        self.assertEqual((result["linked"],result["skipped_groups"]),(1,1))
        self.assertFalse(self.service.catalog.list(self.tid)[0]["selected"])
        retried=self.run_transfer(lambda url,**kw:Body(url),previous=job,action="retry")
        self.assertEqual(retried["status"],"completed",retried["error"])
        self.assertEqual(self.http.call_count,1)
        result=self.manager.import_images(self.tid,job["id"],self.service.catalog)
        self.assertEqual((result["linked"],result["skipped_groups"]),(1,0))
        self.assertEqual(result["already_linked"],1)
        registered = [f["registration"] for f in self.manager.get(self.tid,job["id"])["files"] if "registration" in f]
        self.assertEqual(registered,["linked","linked"])
        self.assertEqual(len(self.service.catalog.list(self.tid)),2)

    def test_registration_checks_selected_label_again(self):
        self.plan(labels=True)
        job=self.run_transfer(lambda url,**kw:Body(url,xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(job["status"],"completed")
        self.output.with_suffix(".xml").write_bytes(b"changed")
        self.assertIn("changed",[f.get("registration") for f in self.manager.get(self.tid,job["id"])["files"]])
        with self.assertRaisesRegex(ValidationError,"xml.*变化"):
            self.manager.import_images(self.tid,job["id"],self.service.catalog)
        self.assertFalse(self.service.catalog.list(self.tid))

    def test_histories_retain_older_searches_manifests_and_paused_transfers(self):
        self.plan()
        old = self.run_transfer(lambda url, **kw: Body(url))
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET status='paused' WHERE id=?", (old["id"],))
            for i in range(51):
                key = "new-" + str(i)
                db.execute("""INSERT INTO download_jobs SELECT ?, task_id, search_id, manifest_id,
                    target_directory, plan_sha256, 'completed', NULL, mode, attempts, created_at, updated_at,
                    NULL FROM download_jobs WHERE id=?""", (key, old["id"]))
                db.execute("""INSERT INTO searches SELECT ?, task_id, revision, created_at, document, selection
                            FROM searches WHERE id=?""", (key, self.sid))
                db.execute("""INSERT INTO download_manifests SELECT ?, task_id, search_id, created_at, document
                            FROM download_manifests WHERE id=?""", (key, self.manifest["id"]))
        self.assertEqual(self.service.searches.history(self.tid)[-1]["id"], self.sid)
        self.assertEqual(self.service.downloads.history(self.tid, self.sid)[-1]["id"], self.manifest["id"])
        rows = self.manager.list(self.tid, overview=True)
        self.assertEqual(len(rows), 52)
        self.assertEqual(rows[-1]["id"], old["id"])
        self.assertEqual(rows[-1]["status"], "paused")
        self.assertEqual(self.manager.get(self.tid, rows[-1]["id"])["file_count"], 1)

    def test_single_timeout_retry_preserves_verified_prefix_and_honors_pause(self):
        self.plan()

        class Cut(Body):
            def read1(self, size):
                if self.tell():
                    raise TimeoutError()
                return self.read(99)

        def reply(url, headers, **kwargs):
            if not headers.get("Range"):
                return Cut(url)
            self.assertEqual(headers["Range"], "bytes=99-")
            self.assertEqual(headers["If-Range"], ETAG)
            return Body(url, RAW[99:], offset=99)

        job = self.run_transfer(reply)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["files"][0]["connection_retries"], 1)
        self.assertEqual(job["files"][0]["resumed_bytes"], 99)
        self.assertEqual(self.output.read_bytes(), RAW)

        def pause(url, **kwargs):
            self.manager.action(self.tid, self.manager.list(self.tid)[0]["id"], "pause")
            raise TimeoutError()

        payload = self.payload | {"target_directory": str(self.target / "another")}
        paused = self.run_transfer(pause, payload=payload)
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(self.http.call_count, 1)
        failed = self.run_transfer(TimeoutError(), paused)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(self.http.call_count, 2)
        self.assertIn("超时", failed["error"])

    def test_download_label_before_cube_verify_md5_readback_and_offline_reopen(self):
        self.plan(labels=True)
        calls = []

        def respond(url, **kwargs):
            calls.append(url)
            return Body(url, xml_for() if url.endswith(".xml") else RAW)

        done = self.run_transfer(respond)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["completed_count"], 2)
        self.assertTrue(calls[0].endswith(".xml"))
        self.assertEqual(done["files"][1]["sha256"], hashlib.sha256(RAW).hexdigest())
        self.assertEqual(done["files"][1]["verification"], "pds4_md5")
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertFalse(list(self.output.parent.glob("*.part")))
        reopened = WorkbenchService(self.root / "state")
        self.assertEqual(reopened.transfers.get(self.tid, done["id"]), done)
        self.assertEqual(reopened.downloads.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
        self.assertEqual(reopened.catalog.list(self.tid), [])
        checked = self.run_transfer(AssertionError("复核不联网"), done, "verify")
        self.assertEqual(checked["status"], "completed")
        self.http.assert_not_called()
        self.output.write_bytes(RAW[:-1] + b"?")
        bad = self.run_transfer(AssertionError("复核不联网"), done, "verify")
        self.assertEqual(bad["status"], "failed")
        self.assertIn("SHA-256", bad["error"])
        self.http.assert_not_called()

    def test_matching_etag_only_resumes_verified_prefix(self):
        self.plan()
        partial = self.run_transfer(lambda url, **k: Body(url, RAW[:270], len(RAW)))
        self.assertEqual(partial["status"], "failed")
        self.assertFalse(self.output.exists())
        self.assertEqual(partial["downloaded_bytes"], 270)

        def respond(url, headers, **params):
            self.assertEqual(headers["Range"], "bytes=270-")
            self.assertEqual(headers["If-Range"], ETAG)
            return Body(url, RAW[270:], offset=270)

        success = self.run_transfer(respond, partial)
        self.assertEqual(success["status"], "completed", success)
        self.assertEqual(success["files"][0]["resumed_bytes"], 270)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(success["attempts"], 2)
        with self.assertRaises(ConflictError):
            self.manager.action(self.tid, success["id"], "resume")

    def test_broken_ranges_changed_etag_and_redirect_never_publish(self):
        self.plan()
        partial = self.run_transfer(lambda url, **k: Body(url, RAW[:90], len(RAW)))
        before = next(self.output.parent.glob("*.part"))
        cases = [
            dict(headers={"Content-Range": "bytes 90-99/120"}),
            dict(headers={"Content-Length": "5"}),
            dict(etag='"new"'),
            dict(headers={"Content-Range": "bytes 0-15/16"}),
            dict(headers={"Content-Encoding": "gzip"}),
        ]
        for bad in cases:
            result = self.run_transfer(lambda url, **k: Body(url, RAW[90:], offset=90, **bad), partial)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(before.read_bytes(), RAW[:90])
            self.assertFalse(self.output.exists())
        result = self.run_transfer(lambda *a, **k: Body("https://other.invalid/elsewhere"), partial)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.output.exists())

    def test_weak_validator_and_ignored_range_restart_cleanly(self):
        self.plan()
        partial = self.run_transfer(
            lambda url, **k: Body(url, b"corrupt previous object", len(RAW), etag='W/"weak"')
        )
        fresh = self.run_transfer(lambda url, **k: Body(url, RAW[:222], len(RAW)), partial)
        self.assertNotIn("Range", self.http.call_args_list[0].kwargs["headers"])
        # 首次从零开始收到强 ETag，之后的自动重试只能复用新的前缀。
        self.assertEqual(self.http.call_args.kwargs["headers"]["Range"],"bytes=222-")
        self.assertEqual(self.http.call_args.kwargs["headers"]["If-Range"],ETAG)
        complete = self.run_transfer(lambda url, **k: Body(url, RAW, etag='"new-version"'), fresh)
        self.assertIn("Range", self.http.call_args.kwargs["headers"])
        self.assertEqual(complete["files"][0]["resumed_bytes"], 0)
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_partial_corruption_and_file_replacement_are_never_silently_adopted(self):
        self.plan()
        partial = self.run_transfer(lambda url, **k: Body(url, RAW[:100], len(RAW)))
        part = next(self.output.parent.glob("*.part"))
        part.write_bytes(b"x" * 100)
        failed = self.run_transfer(AssertionError("不应联网"), partial)
        self.assertIn("断点摘要", failed["error"])
        self.http.assert_not_called()
        self.assertEqual(part.read_bytes(), b"x" * 100)
        part.rename(self.root / "prior")
        part.write_bytes(RAW[:100])
        failed = self.run_transfer(AssertionError("不应联网"), partial)
        self.assertIn("身份不符", failed["error"])
        self.assertFalse(self.output.exists())

    def test_label_md5_mismatch_rejects_complete_corrupt_bytes_then_retry_reuses_label(self):
        self.plan(labels=True)
        result = self.run_transfer(
            lambda url, **k: Body(url, xml_for() if url.endswith(".xml") else RAW[:-1] + b"!")
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["completed_count"], 1)
        self.assertIn("MD5", result["error"])
        self.assertFalse(self.output.exists())
        fixed = self.run_transfer(lambda url, **k: Body(url, RAW), result, "retry")
        self.assertEqual(fixed["status"], "completed")
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_mismatched_xml_and_unsafe_labels_do_not_trigger_image_requests(self):
        self.plan(labels=True)
        bad_xml = [
            xml_for(filename="different.cub"),
            b"<html>not a label</html>",
            b'<!DOCTYPE x [<!ENTITY a "hi">]><File><file_name>&a;</file_name></File>',
        ]
        for i, label in enumerate(bad_xml):
            with self.subTest(i=i):
                payload = self.payload | {"target_directory": str(self.target / str(i))}
                failed = self.run_transfer(lambda url, **k: Body(url, label), payload=payload)
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(self.http.call_count, 1)
                self.assertFalse((self.target / str(i) / self.file["relative_path"]).exists())

    def test_existing_file_and_symlink_targets_are_protected(self):
        self.plan()
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(b"unchanged")
        failed = self.run_transfer(AssertionError("不可覆盖"))
        self.assertEqual(failed["status"], "failed")
        self.http.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"unchanged")
        alias = self.root / "link"
        alias.symlink_to(self.target, target_is_directory=True)
        failed = self.run_transfer(
            AssertionError("不可跟随路径链接"), payload=self.payload | {"target_directory": str(alias)}
        )
        self.assertEqual(failed["status"], "failed")
        self.http.assert_not_called()

    def test_conflicting_creation_at_publish_is_not_overwritten(self):
        self.plan()

        def collision(url, **kwargs):
            self.output.write_bytes(b"created by another task")
            return Body(url)

        failed = self.run_transfer(collision)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(self.output.read_bytes(), b"created by another task")
        failed = self.run_transfer(AssertionError("不采用同名文件"), failed)
        self.assertEqual(failed["status"], "failed")

    def test_queue_pause_cancel_resume_and_lost_worker(self):
        self.plan()

        def pause(job_id, lock):
            with self.assertRaises(ConflictError):
                self.manager.start(self.tid, self.payload)
            self.manager.action(self.tid, job_id, "pause")
            transfer_worker.execute(self.manager.store, job_id)

        with patch.object(self.manager, "_spawn", side_effect=pause):
            paused = self.manager.start(self.tid, self.payload)
        self.assertEqual(paused["status"], "paused")
        cancelled = self.manager.action(self.tid, paused["id"], "cancel")
        self.assertEqual(cancelled["status"], "cancelled")
        with patch.object(self.manager, "_spawn"):
            dead = self.manager.action(self.tid, cancelled["id"], "resume")
        self.assertEqual(dead["status"], "interrupted")
        done = self.run_transfer(lambda url, **k: Body(url), dead)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(self.manager.list(self.tid)), 1)

    def test_selected_subset_http_digest_and_label_size_for_chunked_transfer(self):
        self.plan(labels=True)
        sha = hashlib.sha256(RAW).digest()
        digest = "sha-256=:" + base64.b64encode(sha).decode() + ":"
        payload = self.payload | {"file_ids": [self.file["id"]]}
        result = self.run_transfer(
            lambda url, **k: Body(url, headers={"Repr-Digest": digest}), payload=payload
        )
        self.assertEqual(result["file_count"], 1)
        self.assertEqual(result["files"][0]["verification"], "http_sha256")
        self.assertEqual(self.manager.list(self.tid)[0], {k: v for k, v in result.items() if k != "files"})

        def chunked(url, **kw):
            if url.endswith(".xml"):
                return Body(url, xml_for())
            body = Body(url)
            del body.headers["Content-Length"]
            body.headers["Transfer-Encoding"] = "chunked"
            return body

        result = self.run_transfer(
            chunked, payload=self.payload | {"target_directory": str(self.target / "chunked")}
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["files"][-1]["verification"], "pds4_md5")

    def test_digest_errors_unexpected_formats_and_low_space_do_not_publish(self):
        self.plan()
        wrong = "sha-256=:" + base64.b64encode(bytes(32)).decode() + ":"
        cases = [
            ({"Content-Type": "text/html"}, RAW),
            ({"Repr-Digest": wrong}, RAW),
            ({"Content-Digest": wrong}, RAW),
            ({"Content-Digest": wrong + ", " + wrong}, RAW),
            ({"Content-Digest": "sha-256=:unknown:"}, RAW),
            ({}, b"<Error>Too many requests"),
            ({}, b"Not a cube"),
            ({"Content-Length": "12"}, RAW),
        ]
        for i, (headers, body) in enumerate(cases):
            with self.subTest(i=i):
                target = self.target / str(i)
                failed = self.run_transfer(
                    lambda url, **kw: Body(url, body, headers=headers),
                    payload=self.payload | {"target_directory": str(target)},
                )
                self.assertEqual(failed["status"], "failed")
                self.assertFalse((target / self.file["relative_path"]).exists())
        with patch.object(os, "fstatvfs") as space:
            space.return_value.f_bavail = 0
            space.return_value.f_frsize = 4096
            result = self.run_transfer(lambda url, **kwargs: Body(url))
        self.assertIn("空间不足", result["error"])
        self.assertFalse(self.output.exists())
        self.assertEqual(result["downloaded_bytes"], 0)
        self.assertEqual(self.run_transfer(lambda url, **kw: Body(url), result)["status"], "completed")

    def test_pause_mid_stream_reopen_and_resume_using_verified_offset(self):
        self.plan()

        class SlowBody(Body):
            def read1(response, size):
                block = response.read(198)
                if response.tell() == 198:
                    active = self.manager.list(self.tid)[0]
                    self.manager.action(self.tid, active["id"], "pause")
                return block

        poll = transfer_worker.Transfer.poll
        with patch.object(transfer_worker.Transfer, "poll", lambda transfer, *args: poll(transfer, True)):
            paused = self.run_transfer(lambda url, **kw: SlowBody(url))
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["downloaded_bytes"], 198)
        self.assertFalse(self.output.exists())
        self.manager = WorkbenchService(self.root / "state").transfers
        self.assertEqual(self.manager.get(self.tid, paused["id"]), paused)
        resumed = self.run_transfer(lambda url, **kw: Body(url, RAW[198:], offset=198), paused)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["files"][0]["resumed_bytes"], 198)
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_pause_before_readback_and_lost_worker_after_publication_do_not_redownload(self):
        self.plan()
        fetch = transfer_worker.Transfer.fetch

        def pause(transfer, *args):
            result = fetch(transfer, *args)
            self.manager.action(self.tid, transfer.job["id"], "pause")
            return result

        with patch.object(transfer_worker.Transfer, "fetch", pause):
            paused = self.run_transfer(lambda url, **kw: Body(url))
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["downloaded_bytes"], len(RAW))
        self.assertFalse(self.output.exists())
        publish = archive_files.publish

        def crash_after_link(*args):
            publish(*args)
            raise SystemExit(7)

        with patch.object(archive_files, "publish", crash_after_link), self.assertRaises(SystemExit):
            self.run_transfer(AssertionError("不可重新联网"), paused)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.http.assert_not_called()
        dead = self.manager.get(self.tid, paused["id"])
        self.assertEqual(dead["status"], "interrupted")
        self.assertEqual(dead["files"][0]["status"], "interrupted")
        done = self.run_transfer(AssertionError("原子发布后恢复不能联网"), dead)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["files"][0]["sha256"], hashlib.sha256(RAW).hexdigest())
        self.http.assert_not_called()

    def test_exclusive_publish_when_mounted_folder_disallows_hard_links(self):
        import errno

        self.plan()
        with patch.object(os, "link", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")):
            job = self.run_transfer(lambda url, **kw: Body(url))
            self.assertEqual(job["status"], "completed")
            self.assertEqual(self.output.read_bytes(), RAW)
            other = self.output.with_name("keep.part")
            other.write_bytes(b"second")
            with archive_files.directory(other.parent) as fd, self.assertRaises(FileExistsError):
                archive_files.publish(fd, other.name, self.output.name)
            self.assertEqual(self.output.read_bytes(), RAW)
            self.assertEqual(other.read_bytes(), b"second")

    def test_invalid_ids_manifest_payload_and_concurrent_capacity(self):
        self.plan()
        for invalid in [
            {"file_ids": None},
            {"file_ids": ["bad"]},
            {"file_ids": []},
            {"file_ids": [self.file["id"]] * 2},
            {"url": "https://example.org"},
            {"target_directory": "/"},
            {"target_directory": "../other"},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.manager.start(self.tid, self.payload | invalid)
        self.assertFalse(self.target.exists())
        for bad in [
            {"relative_path": "../../other"},
            {"filename": "other"},
            {"url": "https://example.org/name"},
            {"origins": [None]},
            {"bytes": True},
        ]:
            with self.assertRaises(ValidationError):
                archive_files.verified_files(self.manifest | {"files": [self.file | bad]})

        def spawn(job_id, lock):
            fd = os.dup(lock.fileno())
            self.addCleanup(os.close, fd)

        with patch.object(self.manager, "_spawn", side_effect=spawn):
            self.manager.start(self.tid, self.payload)
            second = self.payload | {"target_directory": str(self.target / "another")}
            self.manager.start(self.tid, second)
            with self.assertRaises(ConflictError):
                self.manager.start(self.tid, second | {"target_directory": str(self.target / "third")})
        self.assertEqual(len(self.manager.list(self.tid)), 2)

    def test_local_api_routes_authorization_task_isolation_and_job_actions(self):
        self.plan()
        other = self.service.store.create_task({"name": "other"})["id"]
        server = LocalServer(self.service)
        self.addCleanup(server.server_close)
        server.start()
        self.addCleanup(server.shutdown)

        def request(path, data=None, method=None, auth=True):
            headers = {"Content-Type": "application/json"}
            if auth:
                headers["Authorization"] = "Bearer " + server.token
            req = urllib.request.Request(
                server.origin + "/api/tasks/" + path,
                data=None if data is None else json.dumps(data).encode(),
                headers=headers,
                method=method,
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, json.load(exc)

        base = self.tid + "/downloads"
        self.assertEqual(request(base, auth=False)[0], 401)
        self.assertEqual(request(base, self.payload | {"file_ids": None})[0], 400)
        self.assertEqual(request(other + "/downloads", self.payload)[0], 404)
        with (
            patch.object(
                self.manager,
                "_spawn",
                side_effect=lambda job_id, lock: transfer_worker.execute(self.manager.store, job_id),
            ),
            patch.object(download_manifest, "request", side_effect=lambda url, **kw: Body(url)),
        ):
            code, job = request(base, self.payload)
            self.assertEqual(code, 200)
            self.assertEqual(job["status"], "completed")
            suffix = "/downloads/" + job["id"]
            self.assertEqual(request(other + suffix)[0], 404)
            self.assertEqual(request(other + suffix + "/verify", {})[0], 404)
            self.assertEqual(request(self.tid + suffix + "/verify", {"url": "other"})[0], 400)
            self.assertEqual(request(self.tid + suffix + "/resume", {})[0], 409)
            self.assertEqual(request(self.tid + suffix + "/verify", {})[1]["status"], "completed")
            self.assertEqual(request(self.tid + suffix + "/import", {})[1]["linked"], 1)
        root = self.tid + "/searches/" + self.sid
        self.assertEqual(
            request(root + "/local-files", {"manifest_id": self.manifest["id"]})[1]["matched_files"], 1
        )
        self.assertEqual(request(root + "/batch-files")[1]["ids"], [])
        self.assertEqual(request(self.tid + "/locations")[1], [])
        self.assertEqual(request(other + "/downloads")[1], [])


@unittest.skipUnless(os.environ.get("PLANETARY_TEST_ARCHIVE") == "1", "仅显式开启时联网读取公开小文件")
class LiveSmallArchiveTest(TransferFixture):
    def test_histogram_and_label_real_child_and_offline_verification(self):
        self.plan(("M013049982SE_hist.csv",), labels=True, real=True)
        self.assertEqual(
            {f["filename"] for f in self.manifest["files"]},
            {"M013049982SE_hist.csv", "M013049982SE_hist.xml"},
        )

        def wait(job):
            end = time.monotonic() + 110
            while job["status"] in ("queued", "running") and time.monotonic() < end:
                time.sleep(0.1)
                job = self.manager.get(self.tid, job["id"])
            if job["status"] in ("queued", "running"):
                self.manager.action(self.tid, job["id"], "cancel")
            self.assertEqual(job["status"], "completed", job.get("error"))
            self.assertEqual(job["files"][-1]["verification"], "pds4_md5")
            for f in job["files"]:
                self.assertEqual(
                    f["sha256"], hashlib.sha256((self.target / f["relative_path"]).read_bytes()).hexdigest()
                )

        job = self.manager.start(self.tid, self.payload)
        self.manager = WorkbenchService(self.root / "state").transfers
        wait(job)
        wait(self.manager.action(self.tid, job["id"], "verify"))
        self.assertEqual(self.service.downloads.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
