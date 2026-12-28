"""可选撞击坑组件。只登记路径，不加载模型、运行程序或改动用户文件。"""

import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

from .auditstate import atomic_json
from .domain import ValidationError
from .environment import small_json


_FIELDS = ("yolo_python", "yolo_dir", "matchcrater")
_PROFILE = "crater-extensions.json"
_MANIFEST = "crater-extension.json"
_DETECTOR = ("crater.py", "utils.py", "v8x.pt")
_PYTHON = re.compile(r"(?:python|pypy)(?:[0-9]+(?:\.[0-9]+)?)?[tdm]*")
_SHELLS = {"bash", "sh", "dash", "ash", "zsh", "fish", "ksh", "csh", "tcsh", "env"}


def file_entry(name, path, kind="data"):
    """仅报告本地文件状态，保留虚拟环境解释器的原始路径。"""
    try:
        present = (path.is_file() and path.stat().st_size > 0
                   and os.access(path, os.R_OK if kind == "data" else os.X_OK))
        if present and kind == "python":
            present = bool(_PYTHON.fullmatch(path.resolve().name))
        if present and kind == "match":
            target = path.resolve().name
            present = target not in _SHELLS and not _PYTHON.fullmatch(target)
        if present and name == "crater.py":
            # yolo_runner 按实际脚本所在位置导入搭配的 utils.py 与权重。
            present = path.resolve().parent == path.parent.resolve()
    except (OSError, RuntimeError, ValueError):
        present = False
    return dict(name=name, path=str(path), present=present)


def _absolute(value):
    if (not isinstance(value, str) or not value.isprintable() or len(value) > 4096
            or not Path(value).is_absolute() or ".." in Path(value).parts):
        raise ValidationError("扩展组件需要有效的本机绝对路径")
    return str(Path(value))


def _directory(root):
    """支持标准扩展目录与原有 02_extract、03_match 布局，不递归扫描。"""
    found = {}
    for key, locations in (
        ("yolo_python", ("yolo/bin/python", "crater-envs/yolov11/bin/python")),
        ("yolo_dir", ("02_extract",)),
        ("matchcrater", ("bin/MatchCrater", "03_match/shadowcam37/bin/MatchCrater")),
    ):
        for relative in locations:
            path = root / relative
            if path.exists():
                found[key] = str(path)
                break
    return found


def _validate(paths):
    for key, value in paths.items():
        path = Path(_absolute(value))
        if key == "yolo_python" and not file_entry("Python", path, "python")["present"]:
            raise ValidationError("请选择 YOLO 环境中可执行的 Python 解释器")
        if key == "matchcrater" and not file_entry("MatchCrater", path, "match")["present"]:
            raise ValidationError("请选择可执行的 MatchCrater 程序")
        if key == "yolo_dir":
            for name in _DETECTOR:
                if not file_entry(name, path/name)["present"]:
                    raise ValidationError("请检查检测目录中的配套文件 " + name)


def _assets(paths):
    result = {}
    if "yolo_dir" in paths:
        result.update({"02_extract/" + name: Path(paths["yolo_dir"]) / name for name in _DETECTOR})
    if "matchcrater" in paths:
        result["bin/MatchCrater"] = Path(paths["matchcrater"])
    return result


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def export_directory(destination, yolo_dir=None, matchcrater=None):
    """仅打包明确选择的算法文件。科研环境和解释器由目标机器提供。"""
    paths = {k: str(Path(v).absolute()) for k, v in (("yolo_dir", yolo_dir),
             ("matchcrater", matchcrater)) if v}
    if not paths:
        raise ValidationError("请指定检测目录或 MatchCrater 程序")
    _validate(paths)
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise ValidationError("目标已存在，请使用新的扩展目录")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "crater"
        hashes = {}
        for relative, source in _assets(paths).items():
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            target.chmod(0o755 if relative == "bin/MatchCrater" else 0o644)
            hashes[relative] = _sha256(target)
        atomic_json(staged / _MANIFEST, dict(schema=1, sha256=hashes))
        staged.rename(destination)


def _check_manifest(directory, paths):
    path = Path(directory) / _MANIFEST
    if not path.exists() and not path.is_symlink():
        return  # 兼容用户已有的解压目录。
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        value = small_json(path, 4096)
        files = _assets(paths)
        if (value.get("schema") != 1 or not isinstance(value.get("sha256"), dict)
                or value["sha256"].keys() != files.keys()
                or any(value["sha256"][name] != _sha256(file) for name, file in files.items())):
            raise ValueError
    except (OSError, ValueError, RecursionError) as exc:
        raise ValidationError("扩展目录与文件校验清单不一致，请重新复制完整的扩展包") from exc


def _read(data_dir):
    path = Path(data_dir) / "dependencies" / _PROFILE
    try:
        if path.is_symlink():
            raise ValueError
        if not path.exists():
            return {}, "", ""
        if not path.is_file():
            raise ValueError
        value = small_json(path, 65536)
        if value.get("schema") != 1 or not isinstance(value.get("bindings"), dict):
            raise ValueError
        bindings = value["bindings"]
        if bindings.keys() - set(_FIELDS):
            raise ValueError
        directory = value["directory"]
        return ({key: _absolute(path) for key, path in bindings.items()},
                _absolute(directory) if directory != "" else "", "")
    except (KeyError, ValueError, OSError, RecursionError):
        return {}, "", "撞击坑扩展配置不可读，请重新指定或恢复自动识别"


def _selection(data_dir):
    bindings, directory, error = _read(data_dir)
    # 已指定的路径即使暂时离线也保留，不能悄悄换成另一份模型。
    detected = _directory(Path(data_dir) / "extensions" / "crater")
    return detected | bindings, bindings, directory, error


def _definition(adapter, prefix, selected, error):
    result = adapter.detail(prefix, bindings=selected)
    if error:
        result.update(runnable=False, reason=error)
    return result


def detail(data_dir, prefix, adapter):
    selected, _, _, error = _selection(data_dir)
    return _definition(adapter, prefix, selected, error)


def report(data_dir, prefix):
    from . import matchcrater, yolo_crater

    selected, bindings, directory, error = _selection(data_dir)
    detector = _definition(yolo_crater, prefix, selected, error)
    matcher = _definition(matchcrater, prefix, selected, error)
    paths = dict(yolo_python=detector["argv_prefix"][0],
                 yolo_dir=str(Path(detector["argv_prefix"][-1]).parent),
                 matchcrater=matcher["argv_prefix"][0])
    for key, value in paths.items():
        if key not in bindings and not Path(value).exists():
            paths[key] = ""
    components = [dict(id=d["name"], title=d["title"], ready=d["runnable"],
                       reason=d["reason"], files=d["component_files"])
                  for d in (detector, matcher)]
    return dict(configured=bool(bindings), directory=directory, paths=paths,
                bindings=bindings, components=components, error=error)


def configure(data_dir, prefix, payload):
    """保存指定路径或接入本地扩展目录，不接收网络地址或执行安装脚本。"""
    if not isinstance(payload, dict):
        raise ValidationError("请指定扩展组件配置")
    directory = ""
    if set(payload) == {"reset"} and payload["reset"] is True:
        bindings = {}
    elif set(payload) == {"directory"}:
        directory = _absolute(payload["directory"])
        bindings = _directory(Path(directory))
        if not bindings or not ({"yolo_dir", "matchcrater"} & bindings.keys()):
            raise ValidationError("未发现撞击坑组件，请检查扩展目录的 02_extract 或 bin/MatchCrater")
    elif set(payload) == set(_FIELDS):
        bindings = {k: _absolute(v) for k, v in payload.items() if v != ""}
    else:
        raise ValidationError("请指定扩展目录、解释器与程序路径，或恢复自动识别")
    _validate(bindings)
    if directory:
        _check_manifest(directory, bindings)
        # 扩展包可以只提供检测或匹配。只校验并更新本包组件，保留已指定的外部解释器等路径。
        previous, _, _ = _read(data_dir)
        bindings = previous | bindings
    root = Path(data_dir) / "dependencies"
    if root.is_symlink():
        raise ValidationError("工作台配置目录不能为符号链接")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json(root / _PROFILE, dict(schema=1, bindings=bindings, directory=directory))
    return report(data_dir, prefix)
