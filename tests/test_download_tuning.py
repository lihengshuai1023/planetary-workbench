"""Adaptive transfer checks using fake clocks, temporary state and local fixtures."""
import shutil
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import aria_download, download_tuning as tuning, transfer_worker
from planetary_workbench.domain import ValidationError
from test_transfers import Body, RAW, RAW_NAME, TransferFixture, xml_for


class RateTests(unittest.TestCase):
    def test_addresses_rotate_then_prefer_faster_only_while_resolved(self):
        rates = tuning.AddressRates()
        addresses = ["a", "b"]
        self.assertEqual(rates.order(addresses), ["a", "b"])
        self.assertEqual(rates.order(addresses), ["b", "a"])
        rates.report("a", 100000, 5)
        rates.report("b", 200000, 5)
        self.assertEqual(rates.order(addresses)[0], "b")
        self.assertEqual(rates.order(["a"]), ["a"])
        self.assertEqual(rates.order(addresses)[0], "a")
        self.assertEqual(addresses, ["a", "b"])

    def test_slow_restart_requires_a_sustained_drop(self):
        monitor = tuning.SlowTransfer()
        with patch.object(tuning.time, "monotonic", side_effect=[0, 30, 45, 60, 90]):
            self.assertFalse(monitor.stalled(2_000_000))
            self.assertFalse(monitor.stalled(8_000_000))
            self.assertFalse(monitor.stalled(8_000_000))
            self.assertTrue(monitor.stalled(8_006_000))
            self.assertFalse(monitor.stalled(10_000_000))


class TuningTests(TransferFixture):
    def test_select_best_observed_profile_and_react_to_degradation(self):
        tuner = tuning.Tuning(self.manager.store, "direct")
        with patch.object(tuning.time, "monotonic") as clock:
            for i, (count, rate) in enumerate(((4, 200), (2, 500), (3, 100), (6, 300), (2, 50))):
                self.assertEqual(tuner.slots, count)
                rows = [dict(id=(i, j), aria_speed=100, status="downloading",
                             smart_connections=tuning.PROFILES[count], downloaded_bytes=0)
                        for j in range(count)]
                clock.return_value = 20 * i
                tuner.observe(rows)
                clock.return_value += 16
                for row in rows:
                    row["downloaded_bytes"] = rate * 16 // count
                tuner.observe(rows)
        self.assertEqual(tuner.slots, 6)

    def test_limit_during_transition_and_backoff(self):
        tuner = tuning.Tuning(self.manager.store, "direct")
        self.assertEqual(tuner.allocation(12, []), (4, 3))
        self.assertEqual(tuner.allocation(3, []), (3, 4))
        self.assertEqual(tuner.allocation(2, [6]), (2, 6))
        self.assertEqual(tuner.allocation(1, []), (1, 6))
        self.assertEqual(tuner.allocation(8, [3, 3, 3, 3]), (4, 0))
        tuner.slots = 2
        self.assertEqual(tuner.allocation(8, [3, 3, 3]), (2, 0))
        self.assertEqual(tuner.allocation(8, [3, 3]), (2, 6))
        tuner.slots = 6
        self.assertEqual(tuner.allocation(9, [2] * 5), (6, 2))
        tuner.result(False)
        tuner.result(False)
        self.assertEqual(tuner.allocation(9, [2]), (1, 0))
        self.assertEqual(tuner.allocation(9, []), (1, 3))
        tuner.result(True)
        self.assertEqual(tuner.allocation(9, []), (6, 2))

    def test_history_tracks_only_stable_download_deltas_and_expires(self):
        store = self.manager.store
        tuner = tuning.Tuning(store, "direct")
        rows = [dict(id=i, aria_speed=100, status="downloading", smart_connections=6,
                     downloaded_bytes=1000000) for i in range(2)]
        with patch.object(tuning.time, "monotonic", side_effect=[0, 16, 32, 48]):
            tuner.observe(rows)
            rows[0]["downloaded_bytes"] += 100
            rows[0]["connection_retries"] = 1
            tuner.observe(rows)
            self.assertFalse(tuner.scores)
            rows[0]["downloaded_bytes"] += 1600
            tuner.observe(rows)
            self.assertEqual(tuner.scores, {2: 100})
            rows[1]["downloaded_bytes"] = 0
            tuner.observe(rows)
            self.assertEqual(tuner.scores, {2: 100})
        self.assertEqual(tuning.Tuning(store, "direct").slots, 2)
        self.assertFalse(tuning.Tuning(store, "system").scores)
        with store.connection() as db:
            db.execute("UPDATE download_profiles SET sampled_at=sampled_at-8*86400")
        self.assertFalse(tuning.Tuning(store, "direct").scores)

    def test_automatic_dual_cub_shares_budget_and_verifies(self):
        names = (RAW_NAME, RAW_NAME.replace("SE.", "SC."))
        self.plan(names, labels=True)
        clients = []
        barrier = threading.Barrier(2, timeout=5)

        def label(url, **kwargs):
            self.assertTrue(url.endswith(".xml"))
            return Body(url, xml_for(filename=url.split("/")[-1].replace(".xml", ".cub")))

        def client(worker, exe, directory, url, count, state):
            clients.append((worker.tuning, int(count)))
            barrier.wait()
            Path(f"/proc/self/fd/{directory}/image").write_bytes(RAW)

        with patch.object(shutil, "which", return_value="aria2c"), patch.object(aria_download, "run_client", client):
            job = self.run_transfer(label, payload=self.payload | {"engine": tuning.ENGINE, "network": "direct"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["network"], "direct")
        self.assertEqual([n for _, n in clients], [6, 6])
        self.assertIs(clients[0][0], clients[1][0])
        self.assertTrue(all(f["verification"] == "pds4_md5" for f in job["files"][2:]))

    def test_no_xml_stays_builtin_and_incompatible_switch_is_refused(self):
        self.plan()
        with patch.object(aria_download, "run_client") as client:
            job = self.run_transfer(lambda url, **kw: Body(url), payload=self.payload | {"engine": tuning.ENGINE})
        self.assertEqual(job["status"], "completed", job.get("error"))
        client.assert_not_called()
        with patch.object(transfer_worker.Transfer, "process", side_effect=transfer_worker.Stopped("pause")):
            old = self.run_transfer(None)
        self.assertEqual(old["status"], "paused")
        with self.assertRaises(ValidationError):
            self.manager.action(self.tid, old["id"], "resume", engine=tuning.ENGINE)
