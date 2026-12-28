"""独立任务进程，冻结来源、监督科学工具和发布控制网。"""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

from . import control_graph as graph, control_edges as edges, control_cache
from .auditstate import atomic_json, fingerprint
from .control_network import (MAX_PREVIEW, _stale, checked_bytes, load_data, network_data,
                              save_version, write_network, _run)
from .data_inventory import record_use
from .dependencies import child_environment
from .domain import ValidationError
from .production import digest, document, locked, worker_locks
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


def _match(run, plan, state, work, restart_sources=()):
    images, prefix = plan["images"], plan["prefix"]
    env = child_environment(prefix)
    env.update(HOME=str(work), TMPDIR=str(work), XDG_CACHE_HOME=str(work), GDAL_PAM_ENABLED="NO",
               GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", PROJ_NETWORK="OFF", GDAL_NUM_THREADS="1")
    schedule=plan["schedule"]
    request=dict(images=images, options=plan["options"], edges=edges.planned(schedule),
                 max_matches=schedule["max_matches"],cache=str(run.resolve()/"cache"))
    if "csv" in plan or "guided" in plan:
        request.update(preview_only=True,edges=[])
    if plan.get("resume_from") and "guided" not in plan:
        retry=schedule.get("sift_retry")
        parent=_run(run.parents[2],state["task_id"],retry["parent"] if retry else plan["resume_from"])
        if retry:
            request["edges"]=retry["pairs"]
        cache=parent/"cache"
        if cache.is_dir() and not cache.is_symlink():
            request["resume"]=str(parent.resolve()/"cache")
    atomic_json(work/"request.json", request)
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
                        state["reused"]=progress.get("reused",{})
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
    raw = graph.validate(load_data(work / "matches.json"),len(images),plan["options"],request["edges"])
    if "csv" in plan:
        from .control_import import parse
        reviewed,records=parse(plan["csv"],[dict(m,**i) for m,i in zip(raw["images"],images)],run.name)
        if reviewed!=schedule:
            raise ValidationError("导入表与原像核验结果不符")
        raw["overrides"]=records
    state["reused"] = raw.get("reused",{})
    raw["schedule"] = schedule
    state["failed_pairs"] = [[p["left"],p["right"]] for p in raw["pairs"] if p.get("failed")]
    if "guided" in plan:
        from .control_ground import solve
        def observe(reused,active):
            state["reused"]=dict(images=0,pairs=reused)
            state["peak_pairs"]=max(state.get("peak_pairs",0),active)

        state["failed_pairs"]=solve(run,plan,work,raw,restart_sources,lambda:_poll(run),
            lambda index,message:_progress(run,state,2*len(images)+index,message),observe)
        state["reused"]=raw["reused"]
    return raw


def execute(run, sha):
    state = document(run / "state.json")
    try:
        plan = document(run / "plan.json")
        if (sha != fingerprint(plan) or state["plan_sha256"] != sha or plan["id"] != run.name
                or state["task_id"] != plan["task_id"] or plan["task_id"] != run.parent.name):
            raise ValidationError("构建记录与影像清单不一致")
        # Compare the approved immutable plans before computing runtime hashes
        # and inserting them into the in-memory image records.
        sources=control_cache.restart_sources(run,plan,lambda:_poll(run)) if "guided" in plan else ()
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
            raw = _match(run, plan, state, work, sources)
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
            raw['identity'] = 'scene_feature'
            network=None
            if plan["schedule"].get("sift_retry"):
                from .control_sift_retry import merge
                network=merge(run,plan,raw,lambda:_poll(run))
            if state["failed_pairs"] and "guided" not in plan and "csv" not in plan:
                from .control_sift_retry import _features
                # A missing checkpoint blocks future inheritance, not publication
                # of the original job's already validated successful matches.
                try:
                    raw["feature_table"]=_features(run,len(images))
                except (OSError,ValidationError):
                    raw["feature_table"]=None
            raw_sha = write_network(publish / "matches.json", raw)
            if network is None:
                network=network_data(state,raw,plan["filters"],poll=lambda:_poll(run))
            if _stale(images):
                raise ValidationError("匹配过程中影像或伴随文件已变化，未发布控制网")
            with locked(run / "control.lock", wait=True):
                _poll(run)
                publish.rename(run / "source")
                n = network["summary"]["points"]
                state.update(status="succeeded", finished_at=now(), completed=state["total"],
                             message=f"已构建 {n} 个同名点" if n else "匹配完成，未保留同名点，请复核筛选条件",
                             previews=previews, raw_sha256=raw_sha)
                state["resumable"]=bool(state["failed_pairs"]) and raw.get("feature_table",True) is not None
                if state["failed_pairs"]:
                    help_text="可仅重试失败项" if state["resumable"] else "特征断点不全，已保留其他量测"
                    state["message"]+=f" · {len(state['failed_pairs'])} 对失败，{help_text}"
                # Retire a finished cache before save_version publishes success.
                # Keep the original cache usable if the commit itself fails.
                cache, retired = run / "cache", work / "finished-cache"
                reusable=control_cache.publish(run,state,plan,lambda:_poll(run))
                recycle = not reusable and not state["failed_pairs"] and cache.is_dir() and not cache.is_symlink()
                if recycle:
                    cache.rename(retired)
                try:
                    save_version(run, state, network)
                except Exception:
                    if recycle:
                        retired.rename(cache)
                    raise
        return
    except Cancelled:
        status, message = "cancelled", "已停止构建，未发布控制网"+control_cache.restart_note(run,state)
    except Exception as exc:
        traceback.print_exc()
        status, message = "failed", str(exc)[:1500] or "控制网构建失败，请核对输入影像"
    state.update(status=status, message=message, finished_at=now(), versions=[])
    atomic_json(run / "state.json", state)


if __name__ == "__main__":
    run_dir, token, slot_fd, worker_fd = sys.argv[1:]
    run = Path(run_dir)
    with worker_locks(run, run.parents[1] / "slot.lock", (slot_fd, worker_fd)):
        execute(run, token)
