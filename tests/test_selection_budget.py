"""离线小样。保留真实选片、清单、传输登记和冻结过程，不启动下载进程。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import archive_files, download_manifest as archive, selection_apply
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import Handler
from planetary_workbench.store import now
import test_effective_selection as selection
import test_label_reuse as label_reuse
from test_transfers import Body


IMAGE = 256 * 128
LABEL = 75


@unittest.skipUnless(selection.AVAILABLE, "需要投影和几何依赖")
class LabelBudgetTests(unittest.TestCase):
    def setUp(self):
        case = self.case = label_reuse.LabelReuse()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.service, self.tid, self.sid = case.s, case.t, case.sid
        self.enterContext(patch.object(archive, "request", side_effect=AssertionError("不得访问公网")))

    def apply(self, *, lose=False, fail=False):
        def page(url, **kwargs):
            if lose:
                self.case.cube.rename(self.case.cube.with_suffix(".bak"))
            return Body(url, (label_reuse.FIXTURES/"file_links_shadowcam.html").read_bytes())
        result = self.service.smart.run(self.tid, self.sid, dict(q=self.case.scene))
        with patch.object(archive, "request", side_effect=ValidationError("未读取来源") if fail else page):
            return self.service.smart.apply(self.tid, self.sid, dict(
                token=result["token"], strategy="local", isolate=True))

    def test_label_only_cannot_be_approved_when_local_cube_disappears(self):
        plan = self.apply()
        mid = plan["manifest_id"]
        before = self.service.downloads.get(self.tid, self.sid, mid)
        moved = self.case.cube.rename(self.case.cube.with_suffix(".bak"))
        with self.assertRaisesRegex(ConflictError, "主文件.*重新计算选片"):
            selection_apply.saved(self.service, self.tid, refresh=True)
        latest = selection_apply.saved(self.service, self.tid)
        self.assertEqual(latest["items"][0]["local"]["state"], "label")
        with patch.object(archive, "request", return_value=Body(before["files"][0]["url"], b"", total=LABEL)):
            report = self.service.downloads.budget(self.tid, self.sid, mid, check=True)
        self.assertEqual((report["known_bytes"], report["unknown_size_count"], report["label_only_scenes"]),
                         (LABEL, 0, 0))
        self.assertEqual((report["status"], report["unresolved_scenes"], report["missing_primary_scenes"]),
                         ("unverified", 1, 1))
        self.assertIn(self.case.scene, report["missing_primary_notice"])
        request = dict(search_id=self.sid, manifest_id=mid, target_directory=str(self.case.root/"out"))
        with patch.object(self.service.transfers, "_spawn", side_effect=AssertionError("不应启动下载")):
            for extra in ({}, dict(budget_confirmation=report["token"])):
                with self.assertRaisesRegex(ConflictError, "主文件"):
                    self.service.transfers.start(self.tid, {**request, **extra})
        self.assertEqual(self.service.downloads.get(self.tid, self.sid, mid), before)
        moved.rename(self.case.cube)
        checked = selection_apply.saved(self.service, self.tid, refresh=True)
        self.assertEqual(checked["download_budget"]["unresolved_scenes"], 0)
        self.assertEqual(checked["download_budget"]["label_only_scenes"], 1)

    def test_previously_downgraded_state_keeps_xml_but_does_not_count_as_complete(self):
        with patch.object(label_reuse.transfer_worker, "link_stereo"):
            job = self.case._supplement()
        record = self.case.root/"labels"/job["files"][0]["relative_path"]
        self.case.cube.rename(self.case.cube.with_suffix(".bak"))
        with self.service.searches.connection() as db:
            db.execute("""UPDATE smart_plans SET document=json_set(document,'$.items[0].local',
                json('{"state":"download","available":false}')) WHERE task_id=?""", (self.tid,))
        budget = selection_apply.saved(self.service, self.tid)["download_budget"]
        self.assertEqual((budget["unresolved_scenes"], budget["downloaded_count"]), (1, 1))
        self.assertEqual(budget["downloaded_bytes"], len(self.case.xml.encode()))
        with self.assertRaisesRegex(ConflictError, "主文件"):
            selection_apply.saved(self.service, self.tid, refresh=True)
        self.assertEqual(record.read_bytes(), self.case.xml.encode())

    def test_missing_cube_at_commit_or_retry_keeps_previous_plan(self):
        plan = self.apply(fail=True)
        self.assertEqual(len(plan["manifest_errors"]), 1)
        with self.assertRaisesRegex(ConflictError, "主文件"):
            self.apply(lose=True)
        with self.assertRaisesRegex(ConflictError, "主文件"):
            selection_apply.retry_manifests(self.service, self.tid, self.sid, plan["version"])
        self.assertEqual(selection_apply.saved(self.service, self.tid)["version"], plan["version"])
        with self.service.searches.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM download_manifests").fetchone()[0], 0)


def page(row):
    doc = selection.catalog(row)
    url = doc["files"][0]["url"]
    # 两种产品，一种标签是本次缺项，另一种属于无关产品，不能计入。
    html = "".join(f'<a href="{f["url"]}">IMG</a><a href="{f["url"][:-3]}LBL">标签</a>'
                   for f in doc["files"] if f["filename"].endswith(".IMG"))
    doc["files"] = archive.parse_files(html, url, row)
    return doc


@unittest.skipUnless(selection.AVAILABLE, "需要投影和几何依赖")
class SelectionBudgetTests(unittest.TestCase):
    def setUp(self):
        sample = self.sample = selection.MaskTests()
        self.addCleanup(sample.doCleanups)
        sample.setUp()
        self.tid, self.sid = sample.tid, sample.sid
        self.planner = sample.svc.downloads
        self.manager = sample.svc.transfers
        self.root = sample.root
        for scene in (sample.a, sample.b):
            sample.mask(scene, sample.whole)
        self.spawn = self.enterContext(patch.object(self.manager, "_spawn", side_effect=self.freeze))
        self.enterContext(patch.object(archive, "request", side_effect=AssertionError("不得访问公网")))

    def freeze(self, jid, lock):
        _, self.frozen, _ = self.manager.store.frozen(jid)
        self.manager.store.finish(jid, "failed", "离线演练")

    def make(self, limit=2*IMAGE, *, split=False, fail=False):
        def discover(row):
            if fail and row["product_id"][:-1] == self.sample.a:
                raise ValidationError("未找到产品")
            return page(row)
        with patch.object(archive, "discover", side_effect=discover), \
                patch.object(selection_apply, "MAX_FILES", 2 if split else 1000):
            rec = self.sample.recommend(mode="stereo", budget=limit)
            plan = self.sample.svc.smart.apply(self.tid, self.sid, dict(
                token=rec["token"], strategy="local", isolate=True))
        self.mid = plan["manifest_id"]
        self.payload = dict(search_id=self.sid, manifest_id=self.mid, target_directory=str(self.root/"out"))
        return plan

    def review(self, check=False, mid=None):
        return self.planner.budget(self.tid, self.sid, mid or self.mid, check=check)

    @staticmethod
    def head(url, **kwargs):
        if kwargs["method"] != "HEAD":
            raise AssertionError("不应读取文件正文")
        return Body(url, b"", total=LABEL if url.endswith("LBL") else IMAGE)

    def test_split_total_includes_labels_and_cannot_be_bypassed_with_subset(self):
        plan = self.make(split=True)
        initial = plan["download_budget"]
        self.assertEqual((initial["parts"], initial["file_count"], initial["unknown_size_count"]), (2, 4, 4))
        self.assertEqual((initial["estimated_bytes"], initial["unknown_labels"]), (2*IMAGE, 2))
        first = self.planner.get(self.tid, self.sid, self.mid)
        payload = dict(self.payload, file_ids=[first["files"][0]["id"]])
        before = self.review()
        with self.assertRaisesRegex(ConflictError, "预算"):
            self.manager.start(self.tid, payload)
        with patch.object(archive, "request", side_effect=self.head) as heads:
            after = self.review(check=True)
            other = self.review(check=True, mid=plan["manifest_ids"][1])
        self.assertEqual(heads.call_count, 4)
        self.assertEqual((after["status"], after["known_bytes"], after["over_bytes"]),
                         ("over", 2*(IMAGE+LABEL), 2*LABEL))
        self.assertEqual(other["known_bytes"], after["known_bytes"])
        self.assertEqual(len(after["files"]), 2)
        self.assertEqual(self.planner.cart(self.tid, self.sid)["file_count"], 0)
        self.assertEqual(self.planner.get(self.tid, self.sid, self.mid), first)
        self.assertEqual(selection_apply.saved(self.sample.svc, self.tid)["download_budget"]["over_bytes"], 2*LABEL)
        self.assertEqual(selection_apply.saved(self.sample.svc, self.tid, version=1)["download_budget"], initial)
        for token in (None, True, before["token"], other["token"]):
            with self.assertRaises((ConflictError, ValidationError)):
                self.manager.start(self.tid, dict(payload, budget_confirmation=token))
        self.spawn.assert_not_called()
        self.assertFalse((self.root/"out").exists())
        job = self.manager.start(self.tid, dict(payload, budget_confirmation=after["token"]))
        self.assertEqual(len(self.frozen), 1)
        self.assertEqual(self.frozen[0]["bytes"], after["files"][self.frozen[0]["id"]]["bytes"])
        with self.assertRaisesRegex(ConflictError, "预算"):
            self.manager.action(self.tid, job["id"], "retry")
        self.manager.action(self.tid, job["id"], "retry", budget_confirmation=job["download_budget"]["token"])
        self.assertEqual(self.spawn.call_count, 2)

    def test_retry_preserves_first_manifest_and_updates_total_even_after_replacement(self):
        plan = self.make(fail=True)
        self.assertEqual(plan["download_budget"]["unresolved_scenes"], 1)
        with patch.object(archive, "request", side_effect=self.head):
            first = self.review(check=True)
        self.assertEqual(first["known_bytes"], IMAGE+LABEL)
        self.assertTrue(first["requires_confirmation"])
        with patch.object(archive, "discover", side_effect=page):
            second = selection_apply.retry_manifests(self.sample.svc, self.tid, self.sid, plan["version"])
        self.assertEqual((second["download_budget"]["parts"], second["download_budget"]["unknown_size_count"]), (2, 2))
        with self.assertRaisesRegex(ConflictError, "变化"):
            self.manager.start(self.tid, dict(self.payload, budget_confirmation=first["token"]))
        with patch.object(archive, "request", side_effect=self.head) as heads:
            complete = self.review(check=True)
        self.assertEqual(heads.call_count, 2)
        self.assertEqual((complete["over_bytes"], complete["unresolved_scenes"]), (2*LABEL, 0))
        # 切换当前方案后历史清单依然要按最后一次补单后的完整版本复核。
        old = self.mid
        self.make(limit=3*IMAGE)
        self.assertEqual(self.review(mid=old)["token"], complete["token"])
        with self.assertRaisesRegex(ConflictError, "预算"):
            self.manager.start(self.tid, dict(self.payload, manifest_id=old))

    def test_local_scene_only_charges_missing_sibling_and_rechecks_on_frozen_request(self):
        self.sample.local()
        plan = self.make(limit=IMAGE+LABEL)
        self.assertEqual(plan["download_budget"]["local_scenes"], 1)
        with patch.object(archive, "request", side_effect=self.head):
            # 通过普通待选的大小检查更新缓存，仍须返回整套方案的结果。
            self.planner.check(self.tid, self.sid)
        actual = self.review()
        self.assertEqual((actual["status"], actual["known_bytes"], actual["label_bytes"]),
                         ("within", IMAGE+LABEL, LABEL))
        job = self.manager.start(self.tid, self.payload)
        file = next(f for f in self.frozen if f["role"] == "raw")
        self.assertEqual(file["bytes"], IMAGE)
        with self.assertRaisesRegex(ValidationError, "大小"):
            archive_files.response_info(Body(file["url"], b"", total=IMAGE+1), file, 0, {})
        with self.assertRaisesRegex(ValidationError, "版本"):
            archive_files.response_info(Body(file["url"], b"", total=IMAGE, etag='"new"'), file, 0, {})
        for state in job["files"]:
            state.update(status="completed", sha256="a"*64, reused=state["role"] == "label")
            self.manager.store.checkpoint(job["id"], state)
        final = self.review()
        self.assertEqual((final["downloaded_bytes"], final["known_bytes"], final["reused_count"]), (IMAGE, IMAGE, 1))
        with self.assertRaisesRegex(ConflictError, "复用"):
            self.manager.start(self.tid, self.payload)

    def test_dedup_shared_urls_and_old_manifest_without_manifest_ids(self):
        plan = self.make()
        with self.sample.svc.searches.connection() as db:
            db.execute("""INSERT INTO download_manifests SELECT 'copy',task_id,search_id,created_at,
                json_set(document,'$.id','copy') FROM download_manifests WHERE id=?""", (self.mid,))
            plan["manifest_ids"].append("copy")
            db.execute("UPDATE smart_plans SET document=?", (json.dumps(plan),))
        with patch.object(archive, "request", side_effect=self.head) as requests:
            both = self.review(check=True)
        self.assertEqual((both["parts"], both["file_count"], requests.call_count), (2, 4, 4))
        for key in ("manifest_ids", "manifests", "download_budget"):
            del plan[key]
        with self.sample.svc.searches.connection() as db:
            db.execute("UPDATE smart_plans SET document=?", (json.dumps(plan),))
        self.assertEqual(self.review()["over_bytes"], 2*LABEL)
        with self.assertRaisesRegex(ConflictError, "预算"):
            self.manager.start(self.tid, self.payload)

    def test_failed_check_is_unknown_next_batch_progresses(self):
        self.make(split=True)
        failed = dict(remote_status="check_failed", checked_at=now(), bytes=None)
        with patch.object(archive, "SIZE_LIMIT", 2), patch.object(archive, "check_file", return_value=failed):
            failed_batch = self.review(check=True)
        self.assertEqual((failed_batch["failed_this_time"], failed_batch["unknown_size_count"]), (2, 4))
        with patch.object(archive, "SIZE_LIMIT", 2), patch.object(archive, "request", side_effect=self.head):
            partial = self.review(check=True)
            complete = self.review(check=True)
        self.assertEqual((partial["unknown_size_count"], complete["unknown_size_count"]), (2, 0))
        self.assertTrue(partial["requires_confirmation"])

    def test_offline_budget_api_and_retry_require_explicit_confirmation(self):
        self.make(split=True)
        path = f"/api/tasks/{self.tid}/searches/{self.sid}/manifest-budget?id={self.mid}"
        downloads = f"/api/tasks/{self.tid}/downloads"

        def dispatch(url, payload=None):
            answers = []
            handler = SimpleNamespace(path=url, command="GET" if payload is None else "POST",
                server=SimpleNamespace(service=self.sample.svc), read_json=lambda *args: payload,
                send_payload=lambda code, body: answers.append((code, body)))
            Handler.dispatch_api(handler, url.partition("?")[0])
            self.assertEqual(answers[0][0], 200)
            return answers[0][1]

        self.assertTrue(dispatch(path)["requires_confirmation"])
        with self.assertRaisesRegex(ValidationError, "自定义地址"):
            dispatch(path, {"url": "https://invalid.example/test"})
        with patch.object(archive, "request", side_effect=self.head):
            result = dispatch(path, {})
        with self.assertRaisesRegex(ConflictError, "预算"):
            dispatch(downloads, self.payload)
        consent = dict(budget_confirmation=result["token"])
        job = dispatch(downloads, dict(self.payload, **consent))
        retry = downloads + "/" + job["id"] + "/retry"
        with self.assertRaisesRegex(ConflictError, "预算"):
            dispatch(retry, {})
        self.assertEqual(dispatch(retry, consent)["attempts"], 2)
