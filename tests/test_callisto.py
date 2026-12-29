"""木卫四扩展回归。工作目录、VICAR 分段、HTTP 响应均为测试夹具。"""

import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import archive_files, callisto_catalog, download_manifest, download_network, transfer_worker
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import LocalServer
from planetary_workbench.service import WorkbenchService


def vicar(file, body="CALLISTO"):
    rim, mod = file["clock"].split(".")
    header = (f"LBLSIZE=512 FORMAT='BYTE' NL=2 NS=8 NB=1 RECSIZE=8 NLB=0 MISSION='GALILEO' SENSOR='SSI' "
              f"TARGET='{body}' PICNO='{file['scene_id']}' RIM={int(rim)} MOD91={int(mod)} "
              "CUT_OUT_WINDOW=(1,1,2,8) ")
    return header.encode().ljust(512, b"\0") + bytes(range(16))


class Response(io.BytesIO):
    def __init__(self, url, body, offset=0):
        super().__init__(body[offset:])
        self.url = url
        self.status = 206 if offset else 200
        self.headers = {"Content-Length": str(len(body) - offset), "ETag": '"version-one"'}
        if offset:
            self.headers["Content-Range"] = f"bytes {offset}-{len(body)-1}/{len(body)}"

    def geturl(self):
        return self.url


class CallistoTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = WorkbenchService(self.root / "state")
        self.addCleanup(self.service.downloads.close)
        self.api = self.service.callisto
        self.task = self.api.dispatch("POST", ["tasks"], {"name": "木卫四试验"})
        self.tid = self.task["id"]
        self.target = self.root / "数据"
        self.request = self.enterContext(patch.object(download_manifest, "request",
                                                       side_effect=AssertionError("禁止真实下载")))

        def run(job_id, lock):
            return transfer_worker.execute(self.api.transfers.store, job_id)

        self.spawn = self.enterContext(patch.object(self.api.transfers, "_spawn", side_effect=run))

    def post(self, action, payload=None):
        return self.api.dispatch("POST", ["tasks", self.tid, *action.split("/")], {} if payload is None else payload)

    def plan(self, *ids):
        saved = self.post("manifests", dict(ids=list(ids)))
        manifest = saved["manifests"][0]
        self.files = {file["url"]: file for file in manifest["files"]}
        self.confirm = dict(manifest_id=manifest["id"], target_directory=str(self.target), confirm=True)
        return manifest

    def respond(self, url, **kw):
        return Response(url, vicar(self.files[url]))

    def test_source_grouping(self):
        catalog = self.api.dispatch("GET", ["catalog"])
        scenes = catalog["scenes"]
        self.assertEqual((len(scenes), len({s["id"] for s in scenes})), (196, 196))
        self.assertEqual(Counter(len(s["files"]) for s in scenes), {1: 114, 2: 80, 3: 2})
        for s in scenes:
            self.assertAlmostEqual(s["e"], (360 - s["w"]) % 360)
        for rows, expected in [
            ([s for s in scenes if max(s["x"], s["z"]) <= 100], (47, 79)),
            ([s for s in scenes if "30CSSTEREO" in s["seq"]], (7, 13)),
            ([s for s in scenes if s["seq"] == "30CSSTEREO01"], (6, 11)),
        ]:
            self.assertEqual((len(rows), sum(len(s["files"]) for s in rows)), expected)
        files = self.plan(*(s["id"] for s in scenes))["files"]
        self.assertEqual(len({f["url"] for f in files}), 280)
        self.assertEqual(len({f["relative_path"] for f in files if f["filename"] == "2900r.img"}), 4)
        self.assertEqual(len({f["filename"] for f in files}), 237)
        self.request.assert_not_called()
        self.spawn.assert_not_called()

    def test_api_authentication_and_isolation(self):
        server = LocalServer(self.service)
        self.addCleanup(server.server_close)
        server.start()
        self.addCleanup(server.shutdown)

        def http(url, data=None, token=True):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + server.token
            req = urllib.request.Request(server.origin + "/api/" + url,
                                         None if data is None else json.dumps(data).encode(), headers)
            with urllib.request.urlopen(req, timeout=4) as res:
                return json.load(res)

        moon = self.service.store.create_task(dict(name="月球试验"))
        self.assertEqual(http("callisto/tasks")[0]["id"], self.tid)
        self.assertEqual(len(http("callisto/catalog")["scenes"]), 196)
        self.assertEqual(http("callisto/tasks", {"name": "新建"})["body_id"], "Callisto")
        self.assertEqual([r["id"] for r in http("tasks")], [moon["id"]])
        for url, data, token, code in [
            ("callisto/catalog", None, False, 401),
            ("tasks/" + self.tid + "/production", None, True, 404),
            ("callisto/tasks/" + moon["id"], None, True, 404),
            ("callisto/tasks", {"name": "test", "goal": "dom"}, True, 400),
            ("callisto/tasks/" + self.tid + "/production", {}, True, 400),
        ]:
            with self.assertRaises(urllib.error.HTTPError) as error:
                http(url, data, token)
            self.assertEqual(error.exception.code, code)
            error.exception.close()

    def test_persistence_selection_and_frozen_paths(self):
        self.assertEqual(self.service.store.list_tasks(), [])
        for ids in ([], ["https://example.org/a.img"], ["usgs", "usgs"], ["figshare"], [None]):
            with self.assertRaises(ValidationError):
                self.post("manifests", {"ids": ids})
        m = self.plan("30C0013", "usgs")
        self.assertEqual(m["file_count"], 4)
        self.assertEqual(m["files"][-1]["bytes"], 114640717)
        self.assertEqual(m["files"][0]["relative_path"], "callisto/ssi/go_0023/c30/callisto/c060514/5565r.img")
        restored = type(self.api)(self.root / "state").detail(self.tid)
        self.assertEqual(restored["manifests"], [m])
        for field, replacement in (("relative_path", "../oops"), ("url", "https://example.org/a.img"),
                                   ("clock", "00000000.00"), ("scene_id", "30C0001")):
            changed = dict(m, files=[m["files"][0] | {field: replacement}, *m["files"][1:]])
            with self.assertRaises(ValidationError):
                archive_files.verified_files(changed)
        other = self.api.dispatch("POST", ["tasks"], dict(name="其他木卫四任务"))
        with self.assertRaises(KeyError):
            self.api.dispatch("POST", ["tasks", other["id"], "downloads"], self.confirm)
        for diff in ({"confirm": False}, {"confirm": 1}, {"url": "file:///etc/passwd"},
                     {"target_directory": ""}, {"target_directory": "../bad"}):
            with self.assertRaises(ValidationError):
                self.post("downloads", self.confirm | diff)
        self.assertEqual(self.post("manifests/" + m["id"] + "/remove")["manifests"], [])
        self.assertFalse(self.target.exists())
        self.spawn.assert_not_called()
        self.request.assert_not_called()

    def test_registered_segments_and_reuse(self):
        manifest = self.plan("30C0013")
        self.request.side_effect = self.respond
        detail = self.post("downloads", self.confirm)
        job = detail["downloads"][0]
        self.assertEqual(job["status"], "completed", job["error"])
        self.assertEqual(job["completed_count"], 3)
        self.assertEqual([r["status"] for r in detail["local"]], ["verified"] * 3)
        self.assertEqual({r["file_id"] for r in detail["local"]}, {f["id"] for f in manifest["files"]})
        self.assertEqual(self.post("downloads", self.confirm)["downloads"][0]["reused_count"], 3)
        self.assertEqual(self.request.call_count, 3)
        with self.assertRaises(ConflictError):
            self.post("manifests/" + manifest["id"] + "/remove")
        Path(detail["local"][0]["path"]).unlink()
        Path(detail["local"][1]["path"]).write_bytes(b"corrupt")
        self.assertCountEqual([r["status"] for r in self.api.detail(self.tid)["local"]],
                              ["verified", "changed", "missing"])

    def test_usgs_redirect_only_to_the_pinned_mosaic(self):
        file = callisto_catalog.files_for(["usgs"])[0]
        original = file["url"]
        target = ("https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/"
                  "Callisto_Voyager_GalileoSSI_global_mosaic_1km.tif")
        request = urllib.request.Request(original, headers={"Range": "bytes=128-"})
        handler = download_manifest.NoRedirect(asset_url=original)
        redirected = handler.redirect_request(request, None, 302, "Found", {}, target)
        self.assertEqual((redirected.full_url, redirected.get_header("Range")), (target, "bytes=128-"))
        with self.assertRaises(ValidationError):
            handler.redirect_request(request, None, 302, "Found", {}, target)

        response = Response(target, b"")
        response.headers["Content-Length"] = str(file["bytes"])
        _, info = archive_files.response_info(response, file, 0, {})
        self.assertEqual(info["resolved_url"], target)
        for other in (target.replace("https:", "http:"), target + "?other=1",
                      target.replace("Callisto", "Europa"), target.replace("asc-pds-services.", "other.")):
            with self.subTest(url=other):
                with self.assertRaises(ValidationError):
                    download_manifest.NoRedirect(asset_url=original).redirect_request(
                        request, None, 302, "Found", {}, other)
                response.url = other
                with self.assertRaises(ValidationError):
                    archive_files.response_info(response, file, 0, {})
        ssi = callisto_catalog.files_for(["30C0005"])[0]["url"]
        with self.assertRaises(ValidationError):
            download_manifest.NoRedirect(asset_url=ssi).redirect_request(
                urllib.request.Request(ssi), None, 302, "Found", {}, target)

    def test_usgs_version_and_vicar_trailing_label(self):
        file = callisto_catalog.files_for(["usgs"])[0]
        callisto_catalog.verify_download(file, None, file["bytes"], callisto_catalog.USGS_SHA256)
        with self.assertRaises(ValidationError):
            callisto_catalog.verify_download(file, None, file["bytes"], "0" * 64)
        segment = callisto_catalog.files_for(["30C0013"])[0]
        raw = vicar(segment).replace(b"FORMAT='BYTE'", b"EOL=1        ")
        with self.assertRaises(ValidationError):
            callisto_catalog.inspect_vicar(io.BytesIO(raw), len(raw), segment)
        raw += b"LBLSIZE=512 ".ljust(512, b"\0")
        self.assertEqual(callisto_catalog.inspect_vicar(io.BytesIO(raw), len(raw), segment)[:2],
                         (segment["scene_id"], segment["clock"]))

    def test_partial_failure_and_retry(self):
        self.plan("30C0013")

        def fail_one(url, **kw):
            if url.endswith("5566r.img"):
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return self.respond(url)

        self.request.side_effect = fail_one
        detail = self.post("downloads", self.confirm)
        job = detail["downloads"][0]
        self.assertEqual((job["status"], job["completed_count"], len(detail["local"])), ("failed", 2, 2))
        self.assertIn("403", job["error"])
        self.request.side_effect = self.respond
        retried = self.post(f"downloads/{job['id']}/retry")
        self.assertEqual(retried["downloads"][0]["status"], "completed")
        self.assertEqual(self.request.call_count, 4)
        self.assertEqual(len(retried["local"]), 3)

    def test_first_batch_downloads_multiple_ssi_files_to_a_new_directory(self):
        manifest = self.plan("30C0014", "30C0016", "30C0015", "30C0017")
        barrier = threading.Barrier(transfer_worker.SSI_SLOTS, timeout=4)
        first = {f["url"] for f in manifest["files"][:transfer_worker.SSI_SLOTS]}

        def concurrent(url, **kw):
            if url in first:
                barrier.wait()
            return self.respond(url)

        self.request.side_effect = concurrent
        detail = self.post("downloads", self.confirm)
        job = detail["downloads"][0]
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(len(detail["local"]), 8)
        self.assertEqual(self.request.call_count, 8)
        self.assertTrue(all(f["status"] == "verified" for f in detail["local"]))

    def test_ssi_rate_limit_stops_dispatch_before_the_next_group(self):
        self.plan("30C0014", "30C0016", "30C0015", "30C0017", "30C0018")
        self.request.side_effect = urllib.error.HTTPError(callisto_catalog.PDS, 429, "Busy", {}, None)
        job = self.post("downloads", self.confirm)["downloads"][0]
        self.assertEqual(job["status"], "failed")
        self.assertIn("429", job["error"])
        self.assertLessEqual(self.request.call_count, transfer_worker.SSI_SLOTS)
        self.assertTrue(any(f["status"] == "pending" for f in job["files"]))

    def test_download_route_validation_and_retry(self):
        self.plan("30C0005")
        for network in (None, "vpn", "wifi0", {"proxy": "proxy.invalid"}, True):
            with self.assertRaises(ValidationError):
                self.post("downloads", self.confirm | {"network": network})
        self.spawn.assert_not_called()
        seen = []

        def serve(url, **kw):
            seen.append(bool(download_network.handlers()))
            if seen[-1]:
                raise download_network.DirectUnavailable("直连不可用")
            return self.respond(url)

        self.request.side_effect = serve
        job = self.post("downloads", self.confirm | {"network": "direct"})["downloads"][0]
        self.assertEqual((job["network"], job["status"], seen), ("direct", "failed", [True]))
        url = "downloads/" + job["id"] + "/"
        for action, body in (("switch-network", {}), ("resume", {"network": None}),
                             ("retry", {"network": "invalid"}), ("retry", {"proxy": "no"}),
                             ("cancel", {"network": "direct"}), ("pause", {"network": "system"})):
            with self.assertRaises(ValidationError):
                self.post(url + action, body)
        retry = self.post(url + "retry")["downloads"][0]
        self.assertEqual((retry["network"], retry["status"], seen), ("direct", "failed", [True, True]))
        done = self.post(url + "retry", {"network": "system"})["downloads"][0]
        self.assertEqual((done["network"], done["status"], seen), ("system", "completed", [True, True, False]))
        self.assertFalse(done["live_controls"])

    def test_switch_running_route_is_scoped_and_keeps_checkpoint(self):
        file = self.plan("30C0005")["files"][0]
        blob = vicar(file)
        requests = []

        def request(url, headers, **kw):
            requests.append((bool(download_network.handlers()), headers))
            if len(requests) > 1:
                return Response(url, blob, 128)
            stream = Response(url, blob)

            def read(size):
                job = self.api.detail(self.tid)["downloads"][0]
                self.assertTrue(job["live_controls"])
                self.assertEqual(job["network"], "system")
                path = "downloads/" + job["id"] + "/switch-network"
                with self.assertRaises(ValidationError):
                    self.post(path, {"network": "system"})
                pending = self.post(path, {"network": "direct"})["downloads"][0]
                self.assertEqual(pending["request"], "switch:direct")
                return stream.read(128)

            stream.read1 = read
            return stream

        self.request.side_effect = request
        poll = transfer_worker.Transfer.poll
        with patch.object(transfer_worker.Transfer, "poll", lambda worker, force=False: poll(worker, True)):
            detail = self.post("downloads", self.confirm)
        job, = detail["downloads"]
        self.assertEqual((job["network"], job["attempts"], job["status"]), ("direct", 2, "completed"))
        self.assertEqual([x[0] for x in requests], [False, True])
        self.assertEqual(requests[1][1]["Range"], "bytes=128-")
        self.assertEqual(requests[1][1]["If-Range"], '"version-one"')
        self.assertEqual((self.target / file["relative_path"]).read_bytes(), blob)
        self.assertFalse(download_network.handlers())

    def test_pause_resume_keeps_checked_prefix(self):
        file = self.plan("30C0005")["files"][0]
        blob = vicar(file)

        def pause(url, **kw):
            stream = Response(url, blob)

            def read(size):
                with self.api.transfers.store.connection() as db:
                    job_id = db.execute("SELECT id FROM download_jobs").fetchone()[0]
                self.post(f"downloads/{job_id}/pause")
                time.sleep(.22)  # 传输 worker 每 200 ms 轮询一次
                return stream.read(128)

            stream.read1 = read
            return stream

        self.request.side_effect = pause
        job = self.post("downloads", self.confirm)["downloads"][0]
        self.assertEqual((job["status"], job["downloaded_bytes"]), ("paused", 128))
        self.assertFalse((self.target / file["relative_path"]).exists())
        self.request.side_effect = lambda url, **kw: Response(url, blob, 128)
        done = self.post(f"downloads/{job['id']}/resume", {"network": "direct"})["downloads"][0]
        self.assertEqual(done["network"], "direct")
        self.assertEqual(self.request.call_args.kwargs["headers"]["Range"], "bytes=128-")
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual((self.target / file["relative_path"]).read_bytes(), blob)

    def test_invalid_segments_are_not_published(self):
        file = self.plan("30C0005")["files"][0]
        for bad in (b"<html>error</html>", vicar(file, "MOON"), vicar(file)[:-1],
                    vicar(file).replace(b"30C0005", b"30C0006"), vicar(file).replace(b"MOD91=52", b"MOD91=66")):
            self.request.side_effect = lambda url, **kw: Response(url, bad)
            detail = self.post("downloads", self.confirm)
            self.assertEqual(detail["downloads"][0]["status"], "failed")
            self.assertFalse(detail["local"])
            self.assertFalse((self.target / file["relative_path"]).exists())
        with self.assertRaises(ValidationError):
            archive_files.validate_header("moon.img", vicar(file))

    def test_local_registration_and_changed_files(self):
        local = self.root / "renamed.img"
        file = self.plan("30C0013")["files"][1]
        local.write_bytes(vicar(file))
        data = self.post("local", {"path": str(local), "kind": "auto"})
        self.assertEqual(data["local"][0]["file_id"], file["id"])
        self.assertEqual(data["local"][0]["status"], "unverified")
        local.write_bytes(b"<html>")
        self.assertEqual(self.api.detail(self.tid)["local"][0]["status"], "changed")
        with self.assertRaises(ValidationError):
            self.post("local", dict(path=str(local), kind="ssi"))
        cube = self.root / "slope.cub"
        cube.write_bytes(b"Object = IsisCube\nTargetName = Moon\n")
        with self.assertRaises(ValidationError):
            self.post("local", dict(path=str(cube), kind="dem"))
        cube.write_bytes(b"Object = IsisCube\nTargetName = Callisto\n")
        result = self.post("local", dict(path=str(cube), kind="dem"))
        self.assertEqual(result["local"][0]["kind"], "dem")
        self.assertEqual(result["local"][0]["status"], "unverified")
        alias = self.root / "alias.cub"
        alias.symlink_to(cube)
        with self.assertRaises(ValidationError):
            self.post("local", dict(path=str(alias), kind="dem"))
        self.request.assert_not_called()
