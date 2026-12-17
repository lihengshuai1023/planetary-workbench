import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService


class FileCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.service=WorkbenchService(self.root/"state")
        self.task=self.service.store.create_task({"name":"状态检查"})
        self.image=self.root/"input.img";self.image.write_bytes(b"small input")
        self.service.catalog.import_path(self.task["id"],str(self.image))
        self.service.catalog.select_all(self.task["id"],True)
        self.product=self.service.catalog.list(self.task["id"])[0]

    def check(self):
        return self.service.catalog.check(self.task["id"],[self.product["id"]])["results"][0]

    def test_attribute_state_is_persistent_and_does_not_read_image(self):
        self.assertEqual(self.product["availability"],"not_checked")
        original=Path.open
        def guarded(path,*args,**kwargs):
            if path.suffix==".img":raise AssertionError("检查不能读取影像")
            return original(path,*args,**kwargs)
        with patch.object(Path,"open",guarded):result=self.check()
        self.assertEqual(result["status"],"attributes_match")
        reopened=WorkbenchService(self.root/"state").catalog.page(self.task["id"])["items"][0]
        self.assertEqual(reopened["availability"],"attributes_match")
        self.assertTrue(reopened["availability_checked_at"])

    def test_changed_missing_and_non_file_are_distinct_and_selection_is_retained(self):
        self.image.write_bytes(b"different size")
        self.assertEqual(self.check()["status"],"changed")
        self.image.unlink();self.assertEqual(self.check()["status"],"missing")
        self.image.mkdir();self.assertEqual(self.check()["status"],"not_file")
        self.assertTrue(self.service.catalog.list(self.task["id"])[0]["selected"])

    def test_companion_change_is_reported_without_silently_refreshing_metadata(self):
        companion=Path(str(self.image)+".meta.json")
        companion.write_text(json.dumps({"mission":"new metadata"}))
        self.assertEqual(self.check()["status"],"metadata_changed")
        detail=self.service.catalog.detail(self.task["id"],self.product["id"])
        self.assertNotIn("mission",detail["metadata"])
        self.service.catalog.import_path(self.task["id"],str(self.image))
        detail=self.service.catalog.detail(self.task["id"],self.product["id"])
        self.assertEqual(detail["metadata"]["raw_metadata"],{"mission":"new metadata"})
        self.assertEqual(detail["availability"],"not_checked")
        self.assertEqual(self.check()["status"],"attributes_match")

    def test_unknown_ids_are_rejected_before_any_status_update(self):
        with self.assertRaises(KeyError):
            self.service.catalog.check(self.task["id"],[self.product["id"],"other-task-product"])
        self.assertEqual(self.service.catalog.list(self.task["id"])[0]["availability"],"not_checked")
        with self.assertRaises(ValidationError):self.service.catalog.check(self.task["id"],[self.product["id"]]*101)

    def test_csv_includes_availability_timestamp(self):
        self.check();csv=self.service.catalog.export_csv(self.task["id"]).decode("utf-8-sig")
        self.assertIn("availability_checked_at",csv)
        self.assertIn("attributes_match",csv)

    def test_workflow_shows_known_input_problem_without_claiming_execution_ready(self):
        self.image.unlink();self.check()
        plan=self.service.workflow(self.task["id"])
        self.assertEqual(plan["known_problem_inputs"],1)
        self.assertFalse(plan["runnable"])
        self.assertTrue(any("最后文件检查" in reason for reason in plan["nodes"][0]["blockers"]))


if __name__=="__main__":unittest.main()
