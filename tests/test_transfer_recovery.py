"""Live download controls with a temporary workbench and no remote traffic."""
import errno
import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import archive_files, aria_download, download_network, transfer_worker
from planetary_workbench.domain import ConflictError, ValidationError
from test_transfers import Body, ETAG, RAW, RAW_NAME, TransferFixture, xml_for


OTHER = RAW_NAME.replace("SE.", "SC.")


def label(url, **kwargs):
    return Body(url, xml_for(filename=url.split("/")[-1].replace(".xml", ".cub")))


class RecoveryTests(TransferFixture):
    def run_client(self, client):
        with patch.object(aria_download.shutil, "which", return_value="aria2c"), \
                patch.object(aria_download, "run_client", client):
            return self.run_transfer(label, payload=self.payload | {"engine": "aria2-6", "network": "direct"})

    def test_full_restart_counts_only_the_allocated_verified_prefix_once(self):
        self.plan()
        prefix = RAW[:12000]

        def pause(url, **kwargs):
            self.manager.action(self.tid, self.manager.list(self.tid)[0]["id"], "pause")
            return Body(url, prefix, len(RAW), etag='W/"weak"')

        paused = self.run_transfer(pause)
        self.assertEqual((paused["status"], paused["downloaded_bytes"]), ("paused", len(prefix)))
        part = next(self.output.parent.glob("*.part"))
        allocated = min(len(prefix), part.stat().st_blocks * 512)
        needed = len(RAW) - allocated + archive_files.RESERVE
        with patch.object(os, "fstatvfs") as space:
            space.return_value.f_frsize = 1
            space.return_value.f_bavail = needed - 1
            failed = self.run_transfer(lambda url, **kw: Body(url), paused)
            self.assertIn("空间不足", failed["error"])
            self.assertEqual(part.read_bytes(), prefix)
            space.return_value.f_bavail = needed
            done = self.run_transfer(lambda url, **kw: Body(url), failed, "retry")
        self.assertEqual(done["status"], "completed")
        self.assertNotIn("Range", self.http.call_args.kwargs["headers"])
        self.assertEqual(done["files"][0]["resumed_bytes"], 0)
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_ignored_range_preserves_partial_modified_while_waiting_for_response(self):
        self.plan()

        def pause(url, **kwargs):
            self.manager.action(self.tid, self.manager.list(self.tid)[0]["id"], "pause")
            return Body(url, RAW[:128], len(RAW))

        paused = self.run_transfer(pause)
        part = next(self.output.parent.glob("*.part"))
        changed = b"another copy"

        def sync_during_request(url, headers, **kwargs):
            self.assertEqual(headers["Range"], "bytes=128-")
            part.write_bytes(changed)
            return Body(url)

        stopped = self.run_transfer(sync_during_request, paused)
        self.assertEqual(stopped["status"], "failed")
        self.assertEqual(part.read_bytes(), changed)
        self.assertFalse(self.output.exists())

    def test_retry_failed_uses_idle_slot_without_restarting_sibling_or_labels(self):
        self.plan((RAW_NAME, OTHER), labels=True)
        retried = threading.Event()
        calls = []

        def client(worker, exe, directory, url, count, state):
            jid = worker.job["id"]
            self.assertTrue(download_network.handlers())
            name = state["filename"]
            calls.append(name)
            path = Path(f"/proc/self/fd/{directory}/image")
            if name == RAW_NAME and calls.count(name) == 1:
                path.write_bytes(RAW[:50])
                path.with_suffix(".aria2").write_bytes(b"piece map")
                state["downloaded_bytes"] = 50
                raise ValidationError("test failure")
            if name == OTHER:
                for _ in range(150):
                    if self.manager.get(self.tid, jid)["failed_count"]:
                        break
                    time.sleep(.01)
                for _ in range(2):
                    job = self.manager.action(self.tid, jid, "retry-failed")
                    self.assertEqual(job["status"], "running")
                    self.assertIsNone(job["request"])
                self.assertTrue(retried.wait(4), "retry must not wait for the other file to finish")
            else:
                self.assertEqual(path.read_bytes(), RAW[:50])
                self.assertEqual(state["downloaded_bytes"], 50)
                path.with_suffix(".aria2").unlink()
                retried.set()
            path.write_bytes(RAW)

        result = self.run_client(client)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual((result["attempts"], result["failed_count"]), (1, 0))
        self.assertCountEqual(calls, [RAW_NAME, RAW_NAME, OTHER])
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(self.output.read_bytes(), RAW)
        with self.assertRaises(ConflictError):
            self.manager.action(self.tid, result["id"], "retry-failed")

    def test_failed_label_retried_before_dependent_images(self):
        self.plan((RAW_NAME, OTHER), labels=True)
        seen = []

        def reply(url, **kw):
            seen.append(url)
            if len(seen) == 1:
                raise ValidationError("temporary label issue")
            if len(seen) == 2:
                jid = self.manager.list(self.tid)[0]["id"]
                job = self.manager.action(self.tid, jid, "retry-failed")
                self.assertEqual(job["files"][0]["status"], "retry_queued")
            return label(url) if url.endswith(".xml") else Body(url)

        result = self.run_transfer(reply)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(seen[0], seen[2])
        self.assertEqual(len(seen), 5)

    def test_auto_reconnect_reopens_existing_piece_map_and_stays_direct(self):
        self.plan(labels=True)
        attempts = []

        def client(worker, exe, directory, url, count, state):
            attempts.append(state["network"])
            path = Path(f"/proc/self/fd/{directory}/image")
            if len(attempts) == 1:
                path.write_bytes(RAW[:201])
                path.with_suffix(".aria2").write_bytes(b"piece map")
                state["downloaded_bytes"] = 201
                raise aria_download.ConnectionInterrupted("test disconnect")
            self.assertEqual(path.read_bytes(), RAW[:201])
            self.assertEqual(state["downloaded_bytes"], 201)
            path.with_suffix(".aria2").unlink()
            path.write_bytes(RAW)

        with patch.object(transfer_worker.time, "sleep"):
            job = self.run_client(client)
        self.assertEqual(job["status"], "completed", job["error"])
        self.assertEqual(attempts, ["direct", "direct"])
        self.assertEqual(job["files"][-1]["connection_retries"], 1)
        self.assertEqual(job["files"][-1]["verification"], "pds4_md5")

    def test_aria_exit_one_only_reconnects_with_a_control_file(self):
        pieces = self.root / "pieces"
        pieces.mkdir()
        fd = os.open(pieces, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with patch.object(aria_download.subprocess, "Popen") as spawn, \
                patch.object(aria_download.selectors, "DefaultSelector"):
            process = spawn.return_value.__enter__.return_value
            process.returncode = process.poll.return_value = 1
            args = (None, "aria2c", fd, "https://example.invalid/", "6", {}, [], None)
            with self.assertRaises(ValidationError) as missing:
                aria_download._run_client(*args)
            self.assertNotIsInstance(missing.exception, aria_download.ConnectionInterrupted)
            (pieces / "image.aria2").write_bytes(b"map")
            with self.assertRaises(aria_download.ConnectionInterrupted):
                aria_download._run_client(*args)
            process.returncode = process.poll.return_value = 9
            with self.assertRaisesRegex(ValidationError, "空间不足"):
                aria_download._run_client(*args)

    def test_retry_accepted_as_last_file_fails_is_drained_before_finish(self):
        self.plan()
        checkpoint = self.manager.store.checkpoint

        def queue(job_id, state):
            checkpoint(job_id, state)
            if state["status"] == "failed":
                self.manager.action(self.tid, job_id, "retry-failed")

        with patch.object(self.manager.store, "checkpoint", queue):
            done = self.run_transfer([ValidationError("temporary failure"), Body(self.file["url"])])
        self.assertEqual((done["status"], done["attempts"]), ("completed", 1))
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_immediate_reconnect_bypasses_wait_and_does_not_duplicate(self):
        self.plan()
        def wake(_):
            job = self.manager.list(self.tid)[0]
            self.assertEqual(self.manager.get(self.tid, job["id"])["files"][0]["status"], "reconnecting")
            self.manager.action(self.tid, job["id"], "retry-failed")

        with patch.object(transfer_worker.time, "sleep", side_effect=wake) as wait:
            result = self.run_transfer([OSError(errno.ENETUNREACH, "offline"), Body(self.file["url"])])
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(wait.call_count, 1)
        self.assertEqual(self.http.call_count, 2)
        self.assertNotIn("retry_now", result["files"][0])

    def test_reconnect_bounded_and_pause_wins(self):
        self.plan(labels=True)
        def offline(*args):
            raise aria_download.ConnectionInterrupted("test disconnect")
        with patch.object(transfer_worker.time, "sleep"):
            job = self.run_client(offline)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["files"][-1]["connection_retries"], len(transfer_worker.RECONNECT_DELAYS))

        def pause(_):
            self.manager.action(self.tid, job["id"], "pause")
        with patch.object(transfer_worker.time, "sleep", side_effect=pause), \
                patch.object(aria_download.shutil, "which", return_value="aria2c"), \
                patch.object(aria_download, "run_client", side_effect=offline) as client:
            stopped = self.run_transfer(None, job)
        self.assertEqual(stopped["status"], "paused")
        self.assertEqual(client.call_count, 1)
        self.assertNotIn("reconnect_at", stopped["files"][-1])

    def test_switch_keeps_job_and_resumes_verified_prefix(self):
        self.plan()
        requests = []
        manager, tid = self.manager, self.tid

        class Switching(Body):
            def read1(self, n):
                if self.tell():
                    return self.read(n)
                jid = manager.list(tid)[0]["id"]
                manager.action(tid, jid, "switch-network", network="direct")
                return self.read(205)

        def reply(url, headers, **kw):
            requests.append((bool(download_network.handlers()), headers))
            if len(requests) == 1:
                return Switching(url)
            return Body(url, RAW[205:], offset=205)

        with patch.object(transfer_worker.Transfer, "poll", autospec=True,
                          side_effect=force_poll):
            result = self.run_transfer(reply)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual((result["network"], result["attempts"]), ("direct", 2))
        self.assertEqual([x[0] for x in requests], [False, True])
        self.assertEqual(requests[1][1]["Range"], "bytes=205-")
        self.assertEqual(requests[1][1]["If-Range"], ETAG)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(len(manager.list(tid)), 1)

    def test_user_pause_overrides_pending_switch(self):
        self.plan()
        def reply(url, **kw):
            jid = self.manager.list(self.tid)[0]["id"]
            with self.assertRaises(ValidationError):
                self.manager.action(self.tid, jid, "switch-network", network="system")
            self.manager.action(self.tid, jid, "switch-network", network="direct")
            with self.assertRaises(ConflictError):
                self.manager.action(self.tid, jid, "retry-failed")
            self.manager.action(self.tid, jid, "pause")
            return Body(url)

        result = self.run_transfer(reply)
        self.assertEqual((result["status"], result["network"], result["attempts"]), ("paused", "system", 1))


def force_poll(worker, force=False, original=transfer_worker.Transfer.poll):
    original(worker, True)
