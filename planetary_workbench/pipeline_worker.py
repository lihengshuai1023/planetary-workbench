"""顺序运行已冻结的命令流程。所有步骤成功后，才一起发布本次成果。"""

import hashlib
import json
import re
from pathlib import Path
import shutil
import tempfile
import uuid

from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .catalog import EXTENSIONS
from .domain import ValidationError
from .production import MAX_DOCUMENT, digest, directory, document
from .production_plan import RESERVE
from .store import now

MAX_OUTPUTS = 5000


def initial_state(plan):
    from .pipeline_reuse import summary
    steps = plan["steps"]
    return {
        **summary(plan),
        "message": "等待流程启动",
        "step": 0, "step_count": len(steps),
        "step_names": [step["label"] for step in steps],
        "argvs": [argv for step in steps if "reuse" not in step
                  for argv in step.get("crater", {}).get("argvs", [step["argv"]])],
        "recipe": plan["recipe"], "input_ids": plan["input_ids"], "input_names": plan["input_names"],
    }


def _source(source, completed, staging, steps):
    if "from_step" not in source:
        return source
    index, name = source["from_step"], source["output"]
    if "reuse" in steps[index]:
        # 复用已发布文件只在下游做输入副本时发生，copy 同时核实身份、属性和摘要。
        linked = dict(source, **steps[index]["reuse"]["files"][name])
        del linked["from_step"]
        return linked
    item = completed.get((index, name))
    if not item:
        raise ValidationError(f"{steps[index]['label']} 没有生成 {name}，请核对输出名称及参数")
    if Path(name).suffix.lower() in EXTENSIONS and not item["importable"]:
        raise ValidationError(f"{steps[index]['label']} 的 {name} 不是有效影像，请重新选择上一步的输出")
    # 只引用本次已核验的准确文件名。Worker.copy 制作新副本时同时复核属性和摘要。
    return dict(source, path=str(staging / item["name"]), attrs=item["attrs"], sha256=item["sha256"])


def _filename(number, original):
    prefix = f"{number:03d}-"
    if len(prefix + original) <= 128:
        return prefix + original
    suffix = Path(original).suffix
    tag = "-" + hashlib.sha256(original.encode()).hexdigest()[:12] + (suffix if len(suffix) <= 16 else "")
    return prefix + original[:128 - len(prefix) - len(tag)] + tag


def _restore(worker, plan, staging, records):
    """按展开顺序逐步回读。无有效记录的半步和损坏步骤之后的文件绝不发布。"""
    completed = {}
    restored = 0
    for number, step in enumerate(plan["steps"], 1):
        worker.poll(True)
        path = records / f"{number:03d}.json"
        if not path.is_file():
            break
        try:
            row = document(path)
            if (row["plan_hash"] != worker.token or row["run_id"] != worker.run.name
                    or row["step"] != number or row["digest"] != fingerprint(row["files"])):
                raise ValueError("步骤记录与当前流程不符")
            files = row["files"]
            if not isinstance(files, list) or ("reuse" in step and files) or len(files) + len(completed) > MAX_OUTPUTS:
                raise ValueError("无效的步骤成果列表")
            verified = {}
            for item in files:
                original = item["original_name"]
                name = _filename(number, original)
                target = staging / name
                if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", original)
                        or item["name"] != name or item["step"] != number
                        or item["path"] != str(worker.run / "results" / name)
                        or item["batch"] != step["batch"] or item["step_no"] != step["step_no"]
                        or target.is_symlink() or not target.is_file() or attrs(target.stat()) != item["attrs"]
                        or digest(target, worker.poll) != item["sha256"] or attrs(target.stat()) != item["attrs"]):
                    raise ValueError(f"文件 {name} 已缺失或变化")
                verified[number-1, original] = item
            if len(verified) != len(files):
                raise ValueError("步骤记录包含重名文件")
            completed.update(verified)
            restored = number
        except (OSError, TypeError, KeyError, ValueError, AttributeError, ValidationError) as exc:
            print(f"第 {number} 步断点不可用，将从此步重算 · {exc}", flush=True)
            break
    keep = {item["name"] for item in completed.values()}
    # 中断可能发生在文件移动和写入步骤记录之间。只隔离自己的暂存文件，不跟随链接。
    extra = [p for p in staging.iterdir() if p.name not in keep]
    if staging.name == "results" and (extra or restored != len(plan["steps"])):
        raise ValidationError("已有成果与断点记录不符，未覆盖。请点「复用流程」重新检查")
    if extra:
        quarantine = directory(worker.run, "stale-" + uuid.uuid4().hex, True)
        for path in extra:
            path.rename(quarantine / path.name)
    for path in records.iterdir():
        if re.fullmatch(r"\d{3}\.json", path.name) and int(path.stem) > restored and not path.is_symlink():
            path.unlink()
    worker.save(step=restored, completed_steps=restored, reused_steps=restored,
                checkpoint_bytes=sum(i["size"] for i in completed.values()),
                message=f"已复核并复用 {restored} 步")
    return completed, restored


def run_pipeline(worker, plan, work):
    # 各步骤的写权限只覆盖自己的临时目录，不覆盖暂存区及此前步骤的成果。
    records = directory(worker.run, "steps", True)
    # 若上次在最后一次目录改名后、写终态前被中断，先核对完整的成果再恢复终态。
    moved = (worker.run / "results").exists()
    staging = directory(worker.run, "results" if moved else "pending", not moved)
    worker.save(message="正在核验流程断点和成果摘要")
    if moved and (worker.run / "pending").exists():
        raise ValidationError("成果目录与断点同时存在，未覆盖，请复用流程重新检查")
    completed, restored = _restore(worker, plan, staging, records)
    count = len(plan["steps"])
    if moved:
        worker.save(status="succeeded", outputs=list(completed.values()), checkpoint_bytes=0,
                    finished_at=now(), message=f"已复核全部 {count} 步并恢复发布记录")
        return
    for number, step in enumerate(plan["steps"], 1):
        if number <= restored:
            continue
        worker.step_label = f"{number}/{count} · {step['label']}"
        print("\n" + worker.step_label, flush=True)
        worker.poll(True)
        worker.state.pop("returncode", None)
        worker.save(step=number, message="正在准备输入副本")
        sources = [] if "reuse" in step else [_source(s, completed, staging, plan["steps"]) for s in step["sources"]]
        needed = sum(s["attrs"][2] for s in sources if "reference" not in s) + RESERVE
        if shutil.disk_usage(work).free < needed:
            raise ValidationError(f"此步骤的输入副本及安全余量需要 {needed/1e9:.2f} GB，请先释放磁盘空间")
        with tempfile.TemporaryDirectory(dir=work, prefix=f"step-{number:03d}-") as temp:
            if "reuse" in step:
                print("复用已核对的流程成果 · "+step["reuse"]["run"], flush=True)
                outputs = []
            else:
                folder, outputs = worker.stage(dict(step, sources=sources), Path(temp))
            if len(completed) + len(outputs) > MAX_OUTPUTS:
                raise ValidationError(f"流程成果超过 {MAX_OUTPUTS} 个文件，请减少本次输入或分批运行")
            for item in outputs:
                worker.poll()
                original = item["name"]
                path = folder / original
                target = staging / _filename(number, original)
                if path.resolve() != path or attrs(path.stat()) != item["attrs"] or target.exists():
                    raise ValidationError(f"步骤成果 {original} 已变化或与现有文件重名")
                path.rename(target)
                # 重命名会更新 ctime，后续副本及本地登记均以新属性为准。
                item.update(step=number, batch=step["batch"], step_no=step["step_no"],
                            original_name=original, name=target.name, attrs=attrs(target.stat()),
                            path=str(worker.run / "results" / target.name))
                completed[number-1, original] = item
        if "reuse" not in step and ("yolo" in step or "crater" in step):
            print(worker.outcome, flush=True)
            worker.state.pop("detections", None)
            worker.state.pop("pair_returncodes", None)
        atomic_json(records / f"{number:03d}.json", {
            "run_id": worker.run.name, "plan_hash": worker.token, "step": number,
            "files": outputs, "digest": fingerprint(outputs),
        })
        worker.save(completed_steps=number, checkpoint_bytes=sum(i["size"] for i in completed.values()),
                    message=f"已保存第 {number} 步断点")
        print(f"已核验 {len(outputs)} 个文件", flush=True)
    outputs = list(completed.values())
    # 与 atomic_json 的序列化方式一致，预留终态时间和提示字段。
    if len(json.dumps(dict(worker.state, outputs=outputs), ensure_ascii=False, indent=2).encode()) > MAX_DOCUMENT - 4096:
        raise ValidationError("流程成果记录过大，请减少输入或分批运行")
    if ({p.name for p in staging.iterdir()} != {o["name"] for o in outputs}
            or any((staging / o["name"]).is_symlink() or attrs((staging / o["name"]).stat()) != o["attrs"]
                   for o in outputs)):
        raise ValidationError("暂存成果已变化，请续跑以复核并重算异常步骤")
    worker.state["checkpoint_bytes"] = 0
    reused = sum("reuse" in call for call in plan["steps"][restored:])
    worker.publish(staging, outputs, f"流程完成 · {count} 步 · 恢复 {restored} 步 · 复用历史 {reused} 步 · {len(outputs)} 个文件")
