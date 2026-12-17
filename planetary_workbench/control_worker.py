"""独立任务进程，冻结来源、监督科学工具和发布控制网。"""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

from . import control_graph as graph
from .auditstate import atomic_json, fingerprint
from .control_network import (MAX_PREVIEW, _stale, checked_bytes, load_data, network_data,
                              save_version, write_data)
from .data_inventory import record_use
from .dependencies import child_environment
from .domain import ValidationError
from .production import digest, document, locked
from .production_inputs import check_source
from .store import now


class Cancelled(Exception):
    pass


def _poll(run):
    if (run / "cancel.json").exists():
        raise Cancelled()


def _progress(run, state, completed, message):
    state.update(status="running", message=message, completed=completed)
    atomic_json(run / "state.json", state)


def _match(run, plan, state, work):
    images, prefix = plan["images"], plan["prefix"]
    env = child_environment(prefix)
    env.update(HOME=str(work), TMPDIR=str(work), XDG_CACHE_HOME=str(work), GDAL_PAM_ENABLED="NO",
               GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", PROJ_NETWORK="OFF", GDAL_NUM_THREADS="1")
    atomic_json(work / "request.json", {"images": images, "options": plan["options"]})
    script = Path(__file__).with_name("control_match.py")
    _progress(run, state, len(images), "正在加载匹配工具")
    with (work / "messages.log").open("w+b") as log:
        proc = subprocess.Popen([str(Path(prefix) / "bin/python"), "-I", "-B", str(script)],
                                stdin=subprocess.DEVNULL, stderr=log, stdout=log, env=env, cwd=work)
        try:
            start = time.monotonic()
            previous = None
            while proc.poll() is None:
                _poll(run)
                if time.monotonic() - start > 2*3600:
                    raise ValidationError("匹配超过两小时，请减少景数或特征上限")
                path = work / "progress.json"
                if path.is_file():
                    progress = document(path)
                    if progress != previous:
                        _progress(run, state, len(images)+progress["completed"], progress["message"])
                        previous = progress
                time.sleep(.2)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        _poll(run)
        if proc.returncode:
            log.seek(max(0, log.tell()-1500))
            error = log.read().decode("utf-8", "replace").strip()
            raise ValidationError(error or "特征匹配进程异常结束，请检查科研环境或减少输入")
    return graph.validate(load_data(work / "matches.json"), len(images), plan["options"])


def execute(run, sha):
    state = document(run / "state.json")
    try:
        plan = document(run / "plan.json")
        if (sha != fingerprint(plan) or state["plan_sha256"] != sha or plan["id"] != run.name
                or state["task_id"] != plan["task_id"] or plan["task_id"] != run.parent.name):
            raise ValidationError("构建记录与影像清单不一致")
        images = plan["images"]
        hashes = set()
        for i, source in enumerate(images):
            _poll(run)
            _progress(run, state, i, f"核验影像 {i+1}/{len(images)} · {source['name']}")
            source["sha256"] = digest(check_source(source), lambda: _poll(run))
            check_source(source)
            if source["sha256"] in hashes:
                raise ValidationError(f"{source['name']} 与其他输入内容完全相同，请移除重复影像")
            hashes.add(source["sha256"])
        record_use(run.parents[2], [item["path"] for item in images], state["task_id"])
        with tempfile.TemporaryDirectory(dir=run, prefix="working-") as folder:
            work = Path(folder)
            raw = _match(run, plan, state, work)
            _progress(run, state, state["total"]-1, "合并多景同名点并检查控制网连通性")
            publish = work / "source"
            publish.mkdir()
            previews = []
            for i, image in enumerate(images):
                raw["images"][i].update(image)
                path = work / f"{i}.png"
                data = checked_bytes(path, limit=MAX_PREVIEW)
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValidationError("匹配预览格式无效")
                previews.append(hashlib.sha256(data).hexdigest())
                path.rename(publish / path.name)
            raw_sha = write_data(publish / "matches.json", raw)
            network = network_data(state, raw, plan["filters"], poll=lambda: _poll(run))
            if _stale(images):
                raise ValidationError("匹配过程中影像或伴随文件已变化，未发布控制网")
            with locked(run / "control.lock", wait=True):
                _poll(run)
                publish.rename(run / "source")
                n = network["summary"]["points"]
                state.update(status="succeeded", finished_at=now(), completed=state["total"],
                             message=f"已构建 {n} 个同名点" if n else "匹配完成，未保留同名点，请复核筛选条件",
                             previews=previews, raw_sha256=raw_sha)
                save_version(run, state, network)
        return
    except Cancelled:
        status, message = "cancelled", "已停止构建，未发布控制网"
    except Exception as exc:
        traceback.print_exc()
        status, message = "failed", str(exc)[:1500] or "控制网构建失败，请核对输入影像"
    state.update(status=status, message=message, finished_at=now(), versions=[])
    atomic_json(run / "state.json", state)


if __name__ == "__main__":
    # slot.lock 和 worker.lock 由启动进程取得，在本进程退出时一并释放。
    run_dir, token, slot_fd, worker_fd = sys.argv[1:]
    for fd in (slot_fd, worker_fd):
        os.fstat(int(fd))
    execute(Path(run_dir), token)
