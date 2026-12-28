"""可选 WebKit 桌面回归。仅在临时库中运行，归档响应从夹具产生，不访问远程来源。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from planetary_workbench import desktop, download_manifest, online_search, transfer_worker
from planetary_workbench.server import LocalServer
from planetary_workbench.service import WorkbenchService
from test_transfers import Body, FIXTURES, RAW, RAW_NAME, xml_for

CUBE = RAW * 20
LABEL = xml_for(CUBE)


class DelayedFile(Body):
    def read1(self, size):
        time.sleep(0.12)  # 模拟慢速归档，只用于断点回归
        return self.read(min(size, 12000))


def fixture_request(url, method="GET", headers=None, **options):
    if url.startswith("https://data.im-ldi.com/mds/shadowcam_published/"):
        return Body(url, (FIXTURES / "file_links_shadowcam.html").read_bytes())
    assert url.endswith(("M013049982SE.cub", "M013049982SE.xml")), url
    payload = LABEL if url.endswith(".xml") else CUBE
    if method == "HEAD":
        return Body(url, b"", total=len(payload))
    offset = int((headers or {}).get("Range", "bytes=0-")[6:-1])
    return DelayedFile(url, payload[offset:], offset=offset)


def spawn(service, job_id, lock):
    process = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "worker",
            "--data-dir",
            str(service.store.data_dir),
            "--job-id",
            job_id,
            "--lock-fd",
            str(lock.fileno()),
        ],
        start_new_session=True,
        pass_fds=(lock.fileno(),),
        stdin=subprocess.DEVNULL,
    )
    threading.Thread(target=process.wait, daemon=True).start()


def run_window(service, fixture, capture=None, *, script_name="desktop_archive.js", response=None, timeout=55,
               archive_request=fixture_request, checkpoint=None):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2

    server = LocalServer(service)
    server.start()
    script = "window.archiveFixture=" + json.dumps(fixture | {"snapshots": bool(capture)}) + ";\n"
    script += (HERE / script_name).read_text()
    result = {}
    launched = False
    closing = False
    waiting = False
    deadline = time.monotonic() + timeout
    # Two end-to-end paths keep the same window across two workflows. Allow
    # one new interval only after the named assertion in the first has passed.
    reached = False

    def evaluated(view, pending, _data):
        nonlocal waiting, closing, launched, deadline, reached
        waiting = False
        if closing:
            return
        try:
            state = json.loads(view.evaluate_javascript_finish(pending).to_string())
            if not launched and state.get("ready"):
                launched = True
                view.evaluate_javascript(script, -1, None, None, None, None, None)
                return
            now = time.monotonic()
            if checkpoint and not reached and now <= deadline and state.get("checkpoint") == checkpoint:
                reached = True
                deadline = now + timeout
            if state.get("capture"):
                waiting = True
                capture(view, state["capture"], lambda: evaluated_capture(view))
                return
            if state.get("done") or time.monotonic() > deadline:
                result.update(state)
                if checkpoint and (not reached or time.monotonic() > deadline):
                    result["ok"] = False
                    result["incomplete"] = "第二阶段超时" if reached else "未通过第一阶段"
                closing = True
                view.get_toplevel().close()
        except GLib.Error as exc:
            result["error"] = str(exc)
            closing = True
            view.get_toplevel().close()

    def evaluated_capture(view):
        nonlocal waiting
        view.evaluate_javascript("window.archiveTest.capture=null;void 0", -1, None, None, None, None, None)
        waiting = False

    def poll():
        nonlocal waiting
        if closing:
            return False
        for window in Gtk.Window.list_toplevels():
            view = window.get_child()
            if not isinstance(view, WebKit2.WebView) or not (view.get_uri() or "").startswith(server.origin):
                continue
            if time.monotonic() > deadline + 2:
                result["timeout"] = True
                window.destroy()
                return False
            if not waiting and not view.is_loading():
                waiting = True
                view.evaluate_javascript(
                    "JSON.stringify(window.archiveTest || {ready:document.body.dataset.ready})",
                    -1,
                    None,
                    None,
                    None,
                    evaluated,
                    None,
                )
        return True

    GLib.timeout_add(130, poll)
    if response is None:
        response = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    try:
        with (
            patch.object(online_search, "fetch", side_effect=response if callable(response) else None,
                         return_value=(response, "test")),
            patch.object(download_manifest, "request", side_effect=archive_request),
            patch.object(service.transfers, "_spawn", side_effect=lambda jid, fd: spawn(service, jid, fd)),
        ):
            desktop.run_desktop(server)
    finally:
        server.shutdown()
        server.server_close()
    if not result.get("ok"):
        raise RuntimeError("WebKit 文件工作流回归失败 " + str(result))
    return result


def main(capture=None):
    with tempfile.TemporaryDirectory(prefix="lunar-desktop-transfer-") as directory:
        root = Path(directory)
        service = WorkbenchService(root / "state")
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "月球南极 · ShadowCam"})
        service.store.update_task(
            task["id"],
            {
                "revision": task["revision"],
                "task": {k: task[k] for k in ("name", "goal", "notes")},
                "region": {
                    "kind": "rectangle",
                    "bounds": {"west": -80, "east": -77, "south": -88, "north": -87},
                },
            },
        )
        other = service.store.create_task({"name": "独立观测"})
        locations = [root / "磁盘 A", root / "磁盘 B"]
        for folder in locations:
            folder.mkdir()
            (folder / RAW_NAME).write_bytes(CUBE)
        fixture = {
            "task": task["id"],
            "other": other["id"],
            "roots": list(map(str, locations)),
            "target": str(root / "新下载"),
        }
        first = run_window(service, fixture | {"first": True}, capture)
        reopened = WorkbenchService(root / "state")
        run_window(reopened, fixture | {"first": False, "job": first["job"]}, capture)
        job = reopened.transfers.get(task["id"], first["job"])
        assert job["status"] == "completed" and job["mode"] == "verify"
        assert (Path(fixture["target"]) / job["files"][-1]["relative_path"]).read_bytes() == CUBE
        assert all((p / RAW_NAME).read_bytes() == CUBE for p in locations)
        print(
            "WebKit archive flow passed: polar filtering, batch, two roots, pause, resume, close, reopen, verify, index, switch."
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        del sys.argv[1]
        with patch.object(download_manifest, "request", side_effect=fixture_request), patch("planetary_workbench.aria_download.shutil.which", return_value=None):
            raise SystemExit(transfer_worker.main())
    main()
