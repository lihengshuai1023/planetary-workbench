"""选步执行时，仅从同一任务已经发布的流程中核对上游成果。

预览确认命令定义、工具、输入引用、上游链和成果记录。工作进程制作输入
副本时再核 SHA-256。历史结果不移动、不重复发布，也不会替代明确选中的步骤。
"""
from pathlib import Path
import re

from .archive_files import attrs
from .auditstate import fingerprint
from .catalog import EXTENSIONS
from .command_jobs import RUN_ID
from .domain import ValidationError
from .pipeline_worker import _filename
from .production import directory, document


def summary(plan):
    chosen = plan.get("requested_steps")
    calls = plan["steps"]
    return dict(requested_steps=chosen,
                skipped=plan.get("skipped", []),
                step_numbers=[c["step_no"] for c in calls],
                step_roles=["reuse" if "reuse" in c else
                            "selected" if chosen is None or c["step_no"]-1 in chosen else "dependency"
                            for c in calls],
                reuse_runs=[c.get("reuse", {}).get("run") for c in calls])


def _keys(plan):
    # 跳过或追加无关分支后，展开序号会变。以原步骤及实际输入代替中间文件的临时编号。
    keys = []
    for call in plan["steps"]:
        step = plan["recipe"]["steps"][call["step_no"]-1]
        arguments = {k:v for k,v in call["params"].items() if "step" not in step["bindings"].get(k, {})}
        sources = []
        for s in call["sources"]:
            if "from_step" in s:
                sources.append(dict(parent=keys[s["from_step"]], output=s["output"], local=s["local"]))
            else:
                sources.append(s)
        cfg = dict(call, params=arguments, sources=sources)
        cfg.pop("reuse", None)
        keys.append(fingerprint([step, cfg]))
    return keys


def _history(service, task, pinned):
    if pinned is not None:
        for name in sorted({r["run"] for r in pinned.values()}):
            try:
                yield service.commands._run(task, name)
            except (KeyError, ValidationError, OSError):
                continue
        return
    try:
        folder = service.commands._folder(task)
        recent = []
        for path in folder.iterdir():
            if RUN_ID.fullmatch(path.name) and not path.is_symlink():
                try:
                    recent.append((path.stat().st_mtime_ns, path))
                except OSError:
                    continue
        # 大量历史记录不应让一次预览无界扫描。更早的结果按需补跑。
        for _, path in sorted(recent, reverse=True)[:32]:
            yield path
    except (KeyError, OSError, ValidationError):
        return


def _outputs(run, state, number, step, published, required):
    # 发布记录、逐步断点和磁盘三方一致，且输出必须属于该运行的独立目录。
    row = document(directory(run, "steps") / f"{number:03d}.json")
    if (row["plan_hash"] != state["plan_hash"] or row["run_id"] != run.name or row["step"] != number
            or row["digest"] != fingerprint(row["files"])):
        return None
    folder = directory(run, "results")
    records = {item["original_name"]: item for item in row["files"]}
    files = {}
    for name in required:
        item = published.get((number, name))
        if item is None or item != records.get(name):
            return None
        path = folder / _filename(number, name)
        if (item["path"] != str(path) or item["name"] != path.name or path.resolve() != path
                or item["batch"] != step["batch"] or item["step_no"] != step["step_no"]
                or not path.is_file() or attrs(path.stat()) != item["attrs"]
                or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                or (path.suffix.lower() in EXTENSIONS and not item["importable"])):
            return None
        files[name] = {k:item[k] for k in ("path", "attrs", "sha256")}
    return dict(run=run.name, step=number, files=files)


def _parent_hashes(plan, step, published):
    for s in step["sources"]:
        if "from_step" in s:
            parent = plan["steps"][s["from_step"]]
            if "reuse" in parent:
                yield parent["reuse"]["files"][s["output"]]["sha256"]
            else:
                yield published[s["from_step"]+1, s["output"]]["sha256"]


def _copy_sources(calls):
    """磁盘预算只计真正进入本次运行的文件。上游原片仍保留在各步计划中。"""
    files = {}
    for call in calls:
        if "reuse" in call:
            continue
        for source in call["sources"]:
            if "from_step" in source:
                previous = calls[source["from_step"]]
                if "reuse" not in previous:
                    continue
                source = previous["reuse"]["files"][source["output"]]
            files[source["path"]] = source
    return list(files.values())


def resolve(service, plan, resume_plan):
    chosen = plan["requested_steps"]
    calls = plan["steps"]
    required = {}
    for call in calls:
        for s in call["sources"]:
            if "from_step" in s and calls[s["from_step"]]["step_no"] - 1 not in chosen:
                required.setdefault(s["from_step"], set()).add(s["output"])
    if not required:
        return
    # 续跑只核对原计划引用的历史版本，之后新增的运行不能改变已冻结的执行范围。
    pinned = None
    if resume_plan is not None:
        pinned = {i:c["reuse"] for i,c in enumerate(resume_plan["steps"]) if "reuse" in c}
    keys = _keys(plan)
    wanted = {keys[i]: i for i in required if pinned is None or i in pinned}
    candidates = {}
    for run in _history(service, plan["task_id"], pinned):
        if not wanted:
            break
        try:
            state = document(run / "state.json")
            if (state["id"] != run.name or state["task_id"] != plan["task_id"]
                    or state["engine"] != "pipeline" or state["status"] != "succeeded"):
                continue
            old = document(run / "plan.json")
            if old["task_id"] != plan["task_id"] or state["plan_hash"] != fingerprint(old):
                continue
            published = {(r["step"],r["original_name"]): r for r in state["outputs"]}
            for n,key in enumerate(_keys(old), 1):
                step = old["steps"][n-1]
                if key not in wanted or "reuse" in step:
                    continue
                i = wanted[key]
                if pinned is not None and pinned[i]["run"] != run.name:
                    continue
                try:
                    cached = _outputs(run, state, n, step, published, required[i])
                    if cached:
                        candidates[i] = (cached, list(_parent_hashes(old, step, published)))
                        del wanted[key]
                except (OSError, KeyError, ValidationError):
                    continue
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, ValidationError):
            # 历史版本或损坏的记录不可复用。预览显示需要补跑，用户确认后才能执行。
            continue
    for i in sorted(candidates):
        # 只有上游也复用且实际产物摘要相同的链路才有效。选中重跑的祖先会使后续失效。
        cached, parents = candidates[i]
        if all("reuse" in calls[s["from_step"]] for s in calls[i]["sources"] if "from_step" in s):
            if parents == list(_parent_hashes(plan, calls[i], {})):
                calls[i]["reuse"] = cached
    plan["sources"] = _copy_sources(calls)
