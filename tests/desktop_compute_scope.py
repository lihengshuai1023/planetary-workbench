"""离线 WebKit 回归，模拟资源与回执，真实临时任务库，禁止启动计算。"""
import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from desktop_appearance import snapshots
from planetary_workbench import compute_queue as cq, compute_resources
from planetary_workbench.auditstate import atomic_json
from test_compute_queue import HOST, SPEC


def run(args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    resize = Gtk.Window.set_default_size
    with (
        tempfile.TemporaryDirectory(prefix="queue-scope-") as tmp,
        patch.dict(os.environ, HOME=tmp, WORKBENCH_RENDERER="software"),
        patch("urllib.request.urlopen", side_effect=AssertionError("offline")),
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: resize(win, args.width, args.height)),
        patch.object(compute_resources, "capacity", side_effect=lambda *_: dict(HOST)),
        patch.object(cq.ComputeQueue, "ensure", return_value=None),
    ):
        service = WorkbenchService(Path(tmp) / "state")
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "南极 DOM"})
        tid = task["id"]
        other = service.store.create_task({"name": "月海 DEM"})["id"]
        cmd = "a" * 32
        root = service.store.data_dir / "commands" / tid / cmd
        root.mkdir(parents=True)
        atomic_json(root / "state.json", dict(task_id=tid, id=cmd, name="caminfo", argv=["caminfo"],
                    status="succeeded", outputs=[], created_at="2026-12-25T10:05:00+00:00"))
        ready = []
        with service.compute.write() as db:
            for i, title in enumerate(["西区影像检查", "东区影像检查", "caminfo", "待复核的上游作业", "待复核的计算位置"]):
                info = dict(engine="command", minimum=SPEC, token=str(i) * 36, revision=task["revision"],
                            title=title, summary="离线检查", task_name=task["name"], steps=1)
                job = cq.create(db, tid, info, {}, SPEC, 1)
                if i < 2:
                    ready.append(job["id"])
                    cq.save(db, job, status="ready", message="等待分配资源")
                elif i == 2:
                    cq.save(db, job, status="succeeded", message="完成", run_id=cmd, completed=1)
                elif i == 3:
                    cq.save(db, job, status="held", message="需单独复核", manual_review=True)
                else:
                    cq.save(db, job, status="held", message="需核对传输范围",
                            remote=dict(transport="isolated", label="旧位置", protocol="old", files=2, volume=8192))

        def snapshot():
            data = service.compute.status(tid)
            return dict(jobs={j["info"]["title"]: j["status"] for j in data["items"]},
                        config=data["config"], other=service.compute.limits(other, {})["config"])

        report = {"before": snapshot()}
        capture, failed = snapshots(args.capture) if args.capture else (None, [])
        try:
            report["ui"] = run_window(service, dict(task=tid, other=other, ready=ready, stalled=args.stalled), capture,
                                      script_name="desktop_compute_scope.js", timeout=45)
        finally:
            report["after"] = snapshot()
            if args.capture:
                (args.capture / "record.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        assert not failed, failed
        assert report["after"]["jobs"] == report["before"]["jobs"]
        assert report["after"]["other"] == report["after"]["config"]
        return report["ui"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--stalled", action="store_true", help="额外等待 15 秒，验证停止等待和晚到的回执")
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False))
