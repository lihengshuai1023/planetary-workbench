"""顺序运行已冻结的命令流程。所有步骤成功后，才一起发布本次成果。"""

import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from .archive_files import attrs
from .catalog import EXTENSIONS
from .domain import ValidationError
from .production import MAX_DOCUMENT, directory
from .production_plan import RESERVE

MAX_OUTPUTS = 5000


def initial_state(plan):
    steps = plan["steps"]
    return {
        "message": "等待流程启动",
        "step": 0, "step_count": len(steps),
        "step_names": [step["label"] for step in steps],
        "argvs": [argv for step in steps for argv in step.get("crater", {}).get("argvs", [step["argv"]])],
        "recipe": plan["recipe"], "input_ids": plan["input_ids"], "input_names": plan["input_names"],
    }


def _source(source, completed, staging):
    if "from_step" not in source:
        return source
    index, name = source["from_step"], source["output"]
    item = completed.get((index, name))
    if not item:
        raise ValidationError(f"第 {index+1} 步没有生成 {name}，请核对输出名称及参数")
    if Path(name).suffix.lower() in EXTENSIONS and not item["importable"]:
        raise ValidationError(f"第 {index+1} 步的 {name} 不是有效影像，请重新选择上一步的输出")
    # 只引用本次已核验的准确文件名。Worker.copy 制作新副本时同时复核属性和摘要。
    return dict(source, path=str(staging / item["name"]), attrs=item["attrs"], sha256=item["sha256"])


def _filename(number, original):
    prefix = f"{number:03d}-"
    if len(prefix + original) <= 128:
        return prefix + original
    suffix = Path(original).suffix
    tag = "-" + hashlib.sha256(original.encode()).hexdigest()[:12] + (suffix if len(suffix) <= 16 else "")
    return prefix + original[:128 - len(prefix) - len(tag)] + tag


def run_pipeline(worker, plan, work):
    # 各步骤的写权限只覆盖自己的临时目录，不覆盖暂存区及此前步骤的成果。
    staging = directory(work, "publish", True)
    completed = {}
    count = len(plan["steps"])
    for number, step in enumerate(plan["steps"], 1):
        worker.step_label = f"{number}/{count} · {step['label']}"
        print("\n" + worker.step_label, flush=True)
        worker.poll(True)
        worker.state.pop("returncode", None)
        worker.save(step=number, message="正在准备输入副本")
        sources = [_source(s, completed, staging) for s in step["sources"]]
        needed = sum(s["attrs"][2] for s in sources) + RESERVE
        if shutil.disk_usage(work).free < needed:
            raise ValidationError(f"此步骤的输入副本及安全余量需要 {needed/1e9:.2f} GB，请先释放磁盘空间")
        with tempfile.TemporaryDirectory(dir=work, prefix=f"step-{number:03d}-") as temp:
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
        if "yolo" in step or "crater" in step:
            print(worker.outcome, flush=True)
            worker.state.pop("detections", None)
            worker.state.pop("pair_returncodes", None)
        print(f"已核验 {len(outputs)} 个文件", flush=True)
    outputs = list(completed.values())
    # 与 atomic_json 的序列化方式一致，预留终态时间和提示字段。
    if len(json.dumps(dict(worker.state, outputs=outputs), ensure_ascii=False, indent=2).encode()) > MAX_DOCUMENT - 4096:
        raise ValidationError("流程成果记录过大，请减少输入或分批运行")
    worker.publish(staging, outputs, f"流程完成 · {count} 步 · {len(outputs)} 个文件")
