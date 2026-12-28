"""运行记录和已保存清单按任务、版本及对象编号关联。仅使用本地夹具。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from planetary_workbench.service import WorkbenchService
from planetary_workbench.timeline import timeline
from test_timeline import sample
import test_download_manifest as fixture


class RecordLinks(TestCase):
    def test_queue_links_match_engine_task_and_run(self):
        with TemporaryDirectory() as root:
            app = WorkbenchService(Path(root))
            self.addCleanup(app.downloads.close)
            info = sample(app)
            task, run = info["task"], info["command"]
            with app.store.connection() as db:
                for order, owner, engine, linked in (
                        ("match", task, "command", run),
                        ("different-source", task, "production", run),
                        ("different-task", info["other"], "command", run),
                        ("different-run", task, "command", "z"*32)):
                    meta = json.dumps(dict(engine=engine, run_id=linked))
                    db.execute("INSERT INTO compute_orders VALUES(?,?,?,1,?,?,?)",
                               (order, owner, "succeeded", order, meta, "{}"))
            records = timeline(app, task)
            self.assertFalse(records["issues"])
            self.assertEqual([r["queue_ids"] for r in records["items"] if "queue_ids" in r], [["match"]])

    def test_ordinary_receipt_groups_products_and_preserves_legacy_snapshot(self):
        case=fixture.ManifestTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.addCleanup(case.service.downloads.close)
        a, b = case.catalog(0), case.catalog(1)
        case.select(a, ["M013049982SC.cub"])
        case.select(b, ["M013049982SC.cub"])
        doc = case.create()
        self.assertEqual(doc["scene_count"], 1)
        self.assertEqual([f["role"] for f in doc["files"]].count("label"), 1)
        tid, sid = doc["task_id"], doc["search_id"]
        with case.service.searches.connection() as db:
            for version in (1,2):
                plan = dict(manifest_id=doc["id"] if version==1 else "elsewhere",
                            groups=[{},{}],items=[{},{},{}],options=dict(mode="stereo"))
                db.execute("INSERT INTO selection_history VALUES(?,?,?,?)", (tid, version, sid, json.dumps(plan)))
        metadata = case.client.history(tid,sid)[0]["plan"]
        self.assertEqual((metadata["version"], metadata["scenes"], metadata["pairs"]), (1,3,2))
        self.assertEqual(case.client.get(tid,sid,doc["id"]),doc)
