"""小型离线任务的统一记录和来源隔离。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.jobs import snapshot_for
from planetary_workbench.service import WorkbenchService
from planetary_workbench.timeline import timeline


def sample(service):
    task=service.store.create_task({"name":"时间线测试"})
    tid=task["id"]
    other=service.store.create_task({"name":"无记录任务"})["id"]
    stamp="2026-12-23T05:00:00+00:00"
    audit="f7141cf5-f7d3-4d0d-9a52-82cba0fa8d1f"
    with service.store.connection() as db:
        db.execute("""INSERT INTO runs(id,task_id,snapshot,status,created_at,error,total_count,checked_count)
                    VALUES(?,?,?,?,?,?,?,?)""",
                   (audit,tid,json.dumps(snapshot_for(task,[])),"failed",stamp,"文件已移动",3,1))
    command="a"*32
    for folder,key,data in (
        ("commands",command,dict(name="caminfo",argv=["caminfo"],params={"secret":"do-not-send"},
                  status="succeeded",outputs=[],created_at="2026-12-25T10:05:00+00:00")),
        ("control","b"*32,dict(inputs=[],versions=[],status="failed",message="无共同匹配点",
                  created_at="2026-12-25T08:00:00+00:00")),
        ("production","c"*32,dict(title="正射镶嵌",status="paused",completed=[{}],count=2,revision=1,
                  created_at="2026-12-24T09:03:00+00:00"))
    ):
        root=service.store.data_dir/folder/tid/key
        root.mkdir(parents=True)
        atomic_json(root/"state.json",dict(data,task_id=tid,id=key))
    return dict(task=tid,other=other,command=command,control="b"*32,audit=audit)


def broken_neighbors(service, fixture):
    for source in ("commands", "control"):
        folder = service.store.data_dir / source / fixture["task"]
        broken, foreign = folder / ("d" * 32), folder / ("e" * 32)
        broken.mkdir()
        (broken / "state.json").write_text("{", encoding="utf-8")
        foreign.mkdir()
        atomic_json(foreign / "state.json", dict(id=foreign.name, task_id=fixture["other"],
                    name="其他任务", inputs=[], versions=[], status="failed", created_at="2026-12-25"))


class Timeline(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app=WorkbenchService(Path(tmp.name))
        self.fixture=sample(self.app)
        self.task=self.fixture["task"]

    def test_sources_dates_and_task(self):
        row=dict(id="download",task_id=self.task,status="completed",created_at="2026-12-24T11:00:00+00:00",
                 file_count=2,completed_count=2,reused_count=1)
        with patch.object(self.app.transfers,"list",return_value=[row]),\
             patch("planetary_workbench.command_jobs._view",side_effect=AssertionError("不应读取命令日志")):
            result=timeline(self.app,self.task)
        self.assertFalse(result["issues"])
        self.assertEqual([v["source"] for v in result["items"]],["commands","control","transfers","production","audit"])
        self.assertEqual(result["items"][2]["summary"],"2 / 2 个文件 · 复用 1 个")
        self.assertIn("1 / 2 步",result["items"][3]["summary"])
        self.assertIn("1 / 3 个文件",result["items"][4]["summary"])
        self.assertNotIn("do-not-send",json.dumps(result))
        self.assertFalse(timeline(self.app,self.fixture["other"])["items"])

    def test_problem_is_isolated_and_missing_rows_identified(self):
        with patch.object(self.app.commands,"history",side_effect=ValueError("损坏")),\
             patch.object(self.app.control,"history",return_value=[dict(task_id=self.fixture["other"])]):
            result=timeline(self.app,self.task)
        self.assertEqual(len(result["issues"]),2)
        self.assertEqual([v["source"] for v in result["items"]],["production","audit"])

    def test_corrupt_and_foreign_neighbors_do_not_hide_healthy_records(self):
        broken_neighbors(self.app, self.fixture)
        result = timeline(self.app, self.task)
        self.assertEqual([v["source"] for v in result["items"]], ["commands", "control", "production", "audit"])
        self.assertEqual(len(result["issues"]), 2)
        self.assertTrue(all("2 条" in message for message in result["issues"]))
        for source, key in (("commands", "command"), ("control", "control")):
            history = getattr(self.app, source).history
            self.assertEqual([v["id"] for v in history(self.task, issues=[])], [self.fixture[key]])
            with self.assertRaises(ValueError):
                history(self.task)


if __name__=="__main__":
    unittest.main()
